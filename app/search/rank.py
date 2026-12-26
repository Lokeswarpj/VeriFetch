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
    r"^peps\.python\.org$|^docs\.python\.org$|^www\.postgresql\.org$|^sec\.gov$|^www\.sec\.gov$|"
    r"^developers\.cloudflare\.com$|^docs\.aws\.amazon\.com$|^cloud\.google\.com$|^github\.com$|"
    r"^en\.wikipedia\.org$|^www\.ietf\.org$|^www\.w3\.org$|^developer\.mozilla\.org$|^arxiv\.org$)",
    re.I,
)
_SPAM_HOST_RE = re.compile(
    r"(top\d+|best\d+|reviews?|affiliate|listicle|buzz|coupon|cheap|deals?|compare-?now)",
    re.I,
)
_SPAM_TITLE_RE = re.compile(
    r"\b(top\s+\d+\s+best|best\s+\d+\s+|affiliate|sponsored|buying\s+guide|discount\s+code|promo\s+code|\d+\s+reasons\s+why)\b",
    re.I,
)
_ORIGINAL_EVIDENCE_RE = re.compile(
    r"\b(benchmark|measured|experiment|we\s+tested|latency|methodology|primary\s+source|official\s+filing|form\s+10-k|registry|specification|rfc\s+\d+|judgment|opinion)\b",
    re.I,
)


def _domain_trust_base(host: str, cand: Candidate) -> tuple[float, str]:
    h = host.lower()
    if cand.authority_hint > 0:
        return min(0.95, 0.55 + cand.authority_hint * 0.4), "Primary/configured source"
    if _AUTHORITATIVE_HOST_RE.search(h):
        return 0.88, "Official/authoritative domain"
    if _SPAM_HOST_RE.search(h):
        return 0.25, "Low-trust affiliate/listicle domain"
    if h.endswith(".org"):
        return 0.68, "Organization source"
    return 0.58, "Web source"


def _role_score(cand: Candidate, intent: QueryIntent) -> tuple[float, str | None]:
    if not intent.role_terms:
        return 0.0, None
    path_l = urlparse(cand.url).path.lower()
    hay = f"{path_l} {cand.title} {cand.snippet}".lower()
    hits = [t for t in intent.role_terms if t in hay]
    if not hits:
        return 0.0, None
    bonus = min(3.6, len(hits) * 0.85)
    # Extra URL-path match for role-specific official pages (e.g. /pricing, /limits, /security)
    path_hits = [t for t in intent.role_terms if t in path_l]
    if path_hits:
        bonus += 1.4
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
            score += 1.0
            base_trust = min(1.0, base_trust + 0.06)
            reasons.append("Contains primary evidence/measurements")

        if _SPAM_TITLE_RE.search(cand.title) or _SPAM_HOST_RE.search(host):
            score -= 2.5
            base_trust = max(0.05, base_trust - 0.35)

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
