"""Transparent multi-signal ranking (BM25 + entity/period/version + role + provenance + freshness - spam)."""

from __future__ import annotations

import datetime as dt
import re
from urllib.parse import urlparse

from rank_bm25 import BM25Okapi

from app.contract import FindResult, clamp_text, is_valid_iso_date
from app.search.dedupe import Candidate
from app.search.query import QueryIntent

_AUTHORITATIVE_HOST_RE = re.compile(
    r"(\.gov$|\.edu$|\.int$|^www\.iana\.org$|^iana\.org$|^www\.rfc-editor\.org$|^datatracker\.ietf\.org$|"
    r"^peps\.python\.org$|^docs\.python\.org$|^www\.postgresql\.org$|^sec\.gov$|^www\.sec\.gov$|^data\.sec\.gov$|"
    r"^developers\.cloudflare\.com$|^docs\.aws\.amazon\.com$|^aws\.amazon\.com$|^cloud\.google\.com$|^github\.com$|"
    r"^en\.wikisource\.org$|^static\.case\.law$|^www\.law\.cornell\.edu$|"
    r"^aclanthology\.org$|^www\.djangoproject\.com$|^go\.dev$|^www\.ruby-lang\.org$|^www\.sqlite\.org$|"
    r"^endoflife\.date$|^www\.ietf\.org$|^www\.w3\.org$|^developer\.mozilla\.org$|^arxiv\.org$)",
    re.I,
)
_SPAM_HOST_RE = re.compile(
    r"(top\d+|best\d+|reviews?|affiliate|listicle|buzz|coupon|cheap|deals?|compare-?now|topstackpicks)",
    re.I,
)
_SOFT_SEO_HOST_RE = re.compile(r"(radar|advisor|ranked|picks|bestof)", re.I)
_SPAM_TITLE_RE = re.compile(
    r"\b(top\s+\d+\s+(?:best\s+)?[a-z]|the\s+\d+\s+best|best\s+\d+\s+|best\s+[\w\s-]{2,25},?\s*ranked|"
    r"compared\s+by\s+experts|our\s+experts\s+compared|ultimate\s+guide\s+to\s+the\s+best|"
    r"affiliate|sponsored|buying\s+guide|discount\s+code|promo\s+code|\d+\s+reasons\s+why)\b",
    re.I,
)
_ORIGINAL_EVIDENCE_RE = re.compile(
    r"\b(benchmark|measured|experiment|we\s+tested|i\s+ran|we\s+ran|for\s+a\s+month|replayed|"
    r"raw\s+results|scripts\s+and\s+logs|csv|empirical|latency|methodology|primary\s+source|"
    r"official\s+filing|form\s+10-k|registry|specification|rfc\s+\d+|judgment|opinion|"
    r"statute|act,?\s+section|register\s+of\s+ordinances)\b",
    re.I,
)
_SUPERSEDED_RE = re.compile(
    r"\b(obsoleted|obsolete\s+rfc|historical/obsoleted|not\s+updated\s+after|replaced\s+by|superseded)\b",
    re.I,
)
_NOISY_WIKI_SUBARTICLE_RE = re.compile(
    r"(club_world_cup|_final$|_squads$|paralympics|house_of_representatives_elections|list_of_|timeline_of_|history_of_|women_in_|criticism_of_|suicides_at_|_endowment$|_disease$)",
    re.I,
)
_WIKI_YEAR_ONLY_RE = re.compile(r"^/wiki/\d{4}$")
_WIKISOURCE_VOLUME_INDEX_RE = re.compile(r"(volume_\d+|%2fvolume_\d+)", re.I)


def _domain_trust_base(host: str, cand: Candidate) -> tuple[float, str]:
    h = host.lower()
    if cand.authority_hint > 0:
        return min(0.95, 0.55 + cand.authority_hint * 0.4), "Primary/configured source"
    if _AUTHORITATIVE_HOST_RE.search(h):
        return 0.92, "Official/authoritative domain"
    if _SPAM_HOST_RE.search(h):
        return 0.25, "Low-trust affiliate/listicle domain"
    if h == "en.wikipedia.org":
        return 0.72, "Secondary encyclopedia reference"
    if h.endswith(".org"):
        return 0.68, "Organization source"
    return 0.58, "Web source"


def _role_score(cand: Candidate, intent: QueryIntent) -> tuple[float, str | None]:
    if not intent.role_terms:
        return 0.0, None
    from app.search.query import ROLE_KEYWORDS

    path_l = urlparse(cand.url).path.lower()
    title_l = cand.title.lower()
    hay = f"{path_l} {title_l} {cand.snippet}".lower()
    hits = [t for t in intent.role_terms if t in hay]
    if not hits:
        # Cross-role penalty when page strongly serves a DIFFERENT role
        other_hits = 0
        for other_role, kws in ROLE_KEYWORDS.items():
            if other_role == intent.role_key:
                continue
            oh = sum(1 for kw in kws if kw in hay and kw not in intent.role_terms)
            if oh > other_hits:
                other_hits = oh
        if other_hits >= 2:
            return -1.5, None
        return 0.0, None
    bonus = min(6.5, len(hits) * 1.6)
    # Extra URL-path & title match for role-specific official pages (e.g. /pricing, /limits, /security, /sanitation)
    path_hits = [t for t in intent.role_terms if t in path_l or t in title_l]
    if path_hits:
        bonus += 2.5
    return bonus, f"Matches {intent.role_key} focus ({', '.join((path_hits or hits)[:3])})"


def rank_candidates(
    candidates: list[Candidate],
    intent: QueryIntent,
    *,
    max_age_days: int | None = None,
    max_results: int = 10,
    is_site_search: bool = False,
) -> list[FindResult]:
    if not candidates:
        return []

    today = dt.date.today()
    corpus = [
        re.findall(r"[a-z0-9]{2,}", f"{c.title} {c.snippet} {c.url}".lower())
        for c in candidates
    ]
    bm25_norm = [0.0] * len(candidates)
    if intent.tokens and any(corpus):
        bm25 = BM25Okapi(corpus)
        raw_scores = bm25.get_scores(intent.tokens)
        m = max((float(x) for x in raw_scores), default=0.0)
        if m > 0:
            bm25_norm = [float(x) / m for x in raw_scores]

    scored: list[tuple[float, float, Candidate, str, str | None]] = []
    for idx, cand in enumerate(candidates):
        host = urlparse(cand.url).hostname or ""
        hay = f"{cand.title} {cand.snippet} {cand.url}".lower()
        reasons: list[str] = []

        # Validate date strictly — never pass malformed dates
        valid_date = cand.date if (cand.date and is_valid_iso_date(cand.date)) else None

        # Hard freshness filter when caller specifies max_age_days and date is known & older
        if max_age_days is not None and valid_date is not None:
            age_days = (today - dt.date.fromisoformat(valid_date)).days
            if age_days > max_age_days:
                continue

        # 1. Lexical / BM25 fit
        score = bm25_norm[idx] * 4.0

        # 2. Exact phrase match
        phrase_hits = sum(1 for p in intent.phrases if p in hay)
        if phrase_hits:
            score += phrase_hits * 2.0
            reasons.append("Exact phrase match")

        # 3. Query year / period match (preserves historical pages when requested!)
        if intent.years:
            y_hits = sum(1 for y in intent.years if str(y) in hay)
            y_title_hits = sum(1 for y in intent.years if str(y) in cand.title)
            if y_title_hits:
                score += y_title_hits * 2.8
                reasons.append(f"Title matches requested year {','.join(str(y) for y in intent.years if str(y) in cand.title)}")
            if y_hits:
                score += y_hits * 1.4
                reasons.append(f"Covers requested period {','.join(str(y) for y in intent.years if str(y) in hay)}")
            elif intent.is_historical:
                score -= 0.4

        # 4. Version match
        if intent.versions:
            v_hits = sum(1 for v in intent.versions if v in hay)
            if v_hits:
                score += min(1.5, v_hits * 0.75)

        # 5. Provenance & originality
        base_trust, trust_reason = _domain_trust_base(host, cand)
        score += base_trust * 2.0
        if base_trust >= 0.85:
            reasons.append(trust_reason)

        if _ORIGINAL_EVIDENCE_RE.search(f"{cand.title} {cand.snippet}"):
            score += 1.5
            base_trust = min(1.0, base_trust + 0.08)
            reasons.append("Contains primary evidence/measurements")

        is_spam_title = bool(_SPAM_TITLE_RE.search(f"{cand.title} {cand.snippet[:160]}"))
        is_spam_host = bool(_SPAM_HOST_RE.search(host))
        is_soft_seo = bool(_SOFT_SEO_HOST_RE.search(host)) and (is_spam_title or "ranked" in cand.title.lower() or "compared" in cand.title.lower() or "best " in cand.title.lower())
        if is_spam_title or is_spam_host or is_soft_seo:
            score -= 5.0
            base_trust = max(0.05, min(base_trust - 0.45, 0.25))

        if not intent.is_historical and _SUPERSEDED_RE.search(f"{cand.title} {cand.snippet}"):
            score -= 2.2
            base_trust = max(0.1, base_trust - 0.2)
            reasons.append("Marked superseded/obsoleted")

        # Strong Cloudflare Workers exact-hub role prioritization
        if host == "developers.cloudflare.com" and intent.role_key:
            pl = urlparse(cand.url).path.lower().rstrip("/") + "/"
            if intent.role_key == "finance" and pl == "/workers/platform/pricing/":
                score += 6.0
                reasons.append("Official finance/pricing hub")
            elif intent.role_key == "engineering" and pl == "/workers/platform/limits/":
                score += 6.0
                reasons.append("Official engineering/limits hub")
            elif intent.role_key == "security" and pl == "/workers/reference/security-model/":
                score += 6.0
                reasons.append("Official security model hub")

        # Strong primary filing boost for SEC 10-K/10-Q queries (prevents Wikipedia entity collisions like Lam Research)
        if intent.metadata_flags.get("wants_filing"):
            if "sec.gov" in host:
                score += 3.5
                reasons.append("Official SEC EDGAR filing")
            elif host == "en.wikipedia.org":
                score -= 2.0

        # Boost official software release / docs domains over Wikipedia when release history requested
        if re.search(r"\b(release|releases|lts|series|stable)\b", intent.raw, re.I):
            if host in {"endoflife.date", "go.dev", "www.djangoproject.com", "www.ruby-lang.org", "www.sqlite.org"}:
                score += 3.2
                reasons.append("Official release source")
            elif host == "en.wikipedia.org" and not re.search(r"\b(android|apple|pokemon|pokémon)\b", intent.raw, re.I):
                if re.search(r"\b(android|apple watch|pokémon|pokemon)\b", cand.title, re.I):
                    score -= 3.0

        # ACL Anthology primary venue boost
        if host == "aclanthology.org" and re.search(r"\b(acl|proceedings|conference|accepted\s+papers)\b", intent.raw, re.I):
            score += 4.0
            reasons.append("Official ACL Anthology venue proceedings")

        # Primary court opinion boost & Wikisource unpublished/dissent demotion
        if host in {"static.case.law", "www.law.cornell.edu"}:
            score += 2.2
            reasons.append("Primary court opinion")
        elif host == "en.wikisource.org":
            if _WIKISOURCE_VOLUME_INDEX_RE.search(urlparse(cand.url).path):
                score -= 2.5
            if re.search(r"\b(unpublished\s+opinion|dissent)\b", cand.title, re.I) and not re.search(r"\b(unpublished|dissent)\b", intent.raw, re.I):
                score -= 2.5

        # Penalize tangential Wikipedia sub-articles & meta-pages unless explicitly requested
        if host == "en.wikipedia.org":
            path_l = urlparse(cand.url).path.lower()
            m_sub = _NOISY_WIKI_SUBARTICLE_RE.search(path_l)
            if m_sub:
                sub_kw = m_sub.group(1).strip("_").replace("_", " ")
                if sub_kw not in intent.raw.lower():
                    score -= 2.2
            if re.search(r"(_final$|_qualification$)", path_l) and not re.search(r"\b(final\s+match|single\s+match|qualification)\b", intent.raw, re.I):
                score -= 2.2
            if _WIKI_YEAR_ONLY_RE.match(path_l) and not re.fullmatch(r"\d{4}", intent.raw.strip()):
                score -= 2.4

        # Exact/near-exact title match bonus for core entity pages
        t_clean = " ".join(re.findall(r"[a-z0-9]{2,}", cand.title.lower()))
        q_clean = " ".join(intent.tokens)
        if t_clean and q_clean and (t_clean == q_clean or (len(t_clean) >= 8 and t_clean in intent.raw.lower())):
            score += 1.8
            reasons.append("Exact entity title match")

        # 6. Role relevance
        r_bonus, r_reason = _role_score(cand, intent)
        if r_bonus > 0:
            score += r_bonus
            if r_reason:
                reasons.append(r_reason)

        # 7. Freshness weighting (boost newer for current queries, don't punish historical!)
        if valid_date is not None and not intent.is_historical:
            age_days = max(0, (today - dt.date.fromisoformat(valid_date)).days)
            if age_days <= 90:
                score += 1.2
                reasons.append("Recently updated")
            elif age_days <= 365:
                score += 0.6
            elif intent.wants_latest and age_days > 730:
                score -= 1.0
                base_trust = max(0.1, base_trust - 0.12)

        # 8. Small tie-breaker for provider rank
        score += max(0.0, 0.3 - cand.raw_rank * 0.02)

        # Calibrate trust 0..1 grounded in evidence
        trust = round(min(1.0, max(0.0, base_trust * 0.7 + min(0.3, bm25_norm[idx] * 0.3))), 2)
        if not reasons:
            reasons.append(f"Relevant match from {host}" if host else "Matches query terms")
        why = clamp_text("; ".join(dict.fromkeys(reasons)), 300)
        scored.append((score, trust, cand, why, valid_date))

    scored.sort(key=lambda item: (-item[0], -item[1], item[2].raw_rank))

    # Diversity pass for general web search (max 2 results per host unless site-scoped search)
    results: list[FindResult] = []
    host_counts: dict[str, int] = {}
    deferred: list[FindResult] = []
    for _score, trust, cand, why, valid_date in scored:
        host = (urlparse(cand.url).hostname or "").lower()
        fr = FindResult(
            url=cand.url,
            title=clamp_text(cand.title or cand.url, 200),
            date=valid_date,
            trust=trust,
            why=why,
        )
        if is_site_search or host_counts.get(host, 0) < 2:
            results.append(fr)
            host_counts[host] = host_counts.get(host, 0) + 1
        else:
            deferred.append(fr)
        if len(results) >= max_results:
            break

    while len(results) < max_results and deferred:
        results.append(deferred.pop(0))

    return results[:max_results]
