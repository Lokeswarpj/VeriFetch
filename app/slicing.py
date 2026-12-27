"""Query-aware slicing, deterministic opaque IDs, and BM25 + entity/numeric/date ranking."""

from __future__ import annotations

import re
from typing import Any

from rank_bm25 import BM25Okapi

from app.contract import MAX_OUTLINE, WarningItem, estimate_tokens
from app.extract.structure import ExtractedBlock, ExtractedDocument
from app.extract.tables import format_table_markdown
from app.storage import StoredSlice, StoredSnapshot, compute_slice_id, compute_snapshot_id

_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "in", "on", "at", "of", "to", "for",
    "and", "or", "by", "as", "with", "that", "this", "from", "it", "be", "what", "which",
    "who", "how", "when", "where", "does", "did", "do", "give", "use", "only", "not",
}
_TARGET_SECTION_CHARS = 1500
_TABLE_ATOMIC_MAX_ROWS = 50
_TABLE_CHUNK_ROWS = 28
_TABLE_FALLBACK_CHUNK_ROWS = 20
_TABLE_MAX_CHUNK_TOKENS = 1500

_RECENCY_INTENT_RE = re.compile(
    r"\b(newest|latest|recent|current|two\s+newest|initial\s+releases?|release\s+dates?|stable\s+releases?|lts|feature\s+series|minor\s+series)\b",
    re.I,
)
_INITIAL_SERIES_RE = re.compile(r"\b(initial|first\s+stable|major\s+release|feature\s+series|minor\s+series|lts)\b", re.I)
_PRERELEASE_RE = re.compile(r"\b(rc\d*|beta\d*|alpha\d*|preview|dev|nightly|pre[- ]release)\b", re.I)
_ISO_DATE_EXTRACT_RE = re.compile(r"\b((?:19|20)\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")
_SEMVER_RE = re.compile(r"\b(?:go|ruby|python|django|sqlite|v)?(\d+)\.(\d+)(?:\.(\d+))?\b", re.I)
_CLAIM_QUAL_CUE_RE = re.compile(
    r"\b(not|no|never|only|except|unless|however|runtime|annotation|annotations|rejected|proposed|does\s+not|cannot|won't|without|held|holding|overruled|required)\b",
    re.I,
)

_LOW_SIGNAL_SECTION_RE = re.compile(
    r"\b(references|external\s+links|further\s+reading|see\s+also|bibliography|match\s+reports|notes\s+and\s+references|qualification|do\s+nothing|rejected\s+alternatives|future\s+roadmap)\b",
    re.I,
)
_CHANGE_TABLE_RE = re.compile(
    r"\b(official\s+changes|changes\s+in\s+medal\s+standings|changes\s+by\s+country|disqualif)\b",
    re.I,
)
_NAV_SLICE_RE = re.compile(
    r"\b(supported\s+versions|submit\s+correction|prev\s*\|\s*up\s*\|\s*next|released!\s+documentation|table\s+of\s+contents|view\s+a\s+markdown|internet\s+engineering\s+task\s+force\s*\(ietf\))\b",
    re.I,
)
_NOISE_META_SLICE_RE = re.compile(r"\b(\d+\s+languages\s*-\s*)\b", re.I)


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]{2,}", (text or "").lower()) if t not in _STOP]


def _chunk_section_text(text: str, max_chars: int = _TARGET_SECTION_CHARS) -> list[str]:
    """Split long section text at paragraph/sentence boundaries while keeping qualifiers intact."""
    if len(text) <= max_chars:
        return [text]
    paragraphs = [p.strip() for p in text.split("\n") if p.strip()]
    chunks: list[str] = []
    buf: list[str] = []
    cur_len = 0
    for para in paragraphs:
        if len(para) > max_chars:
            if buf:
                chunks.append("\n".join(buf))
                buf = []
                cur_len = 0
            # Split oversize paragraph cleanly on sentences
            sentences = re.split(r"(?<=[.!?])\s+", para)
            sbuf: list[str] = []
            slen = 0
            for sent in sentences:
                if sbuf and slen + len(sent) > max_chars:
                    chunks.append(" ".join(sbuf))
                    sbuf = [sbuf[-1]] if len(sbuf[-1]) < 220 else []
                    slen = sum(len(x) for x in sbuf)
                sbuf.append(sent)
                slen += len(sent) + 1
            if sbuf:
                chunks.append(" ".join(sbuf))
            continue

        if buf and cur_len + len(para) + 1 > max_chars:
            chunks.append("\n".join(buf))
            buf = []
            cur_len = 0
        buf.append(para)
        cur_len += len(para) + 1
    if buf:
        chunks.append("\n".join(buf))
    return chunks or [text[:max_chars]]


def _build_slices_from_block(
    block: ExtractedBlock,
    snapshot_id: str,
    start_pos: int,
    doc_date: str | None,
) -> list[StoredSlice]:
    out: list[StoredSlice] = []
    pos = start_pos

    if block.kind == "table" and block.table_rows and len(block.table_rows) > 0:
        headers = block.table_header or []
        meta = block.table_meta
        full_md = format_table_markdown(headers, block.table_rows, meta=meta)
        if len(block.table_rows) <= _TABLE_ATOMIC_MAX_ROWS and estimate_tokens(full_md) <= _TABLE_MAX_CHUNK_TOKENS:
            # Keep medium tables (e.g. SEC balance sheets, small census tables) as 1 atomic slice
            sid = compute_slice_id(snapshot_id, "table", pos, full_md)
            out.append(
                StoredSlice(
                    snapshot_id=snapshot_id,
                    slice_id=sid,
                    position=pos,
                    kind="table",
                    title=block.title[:160],
                    heading_path=block.heading_path,
                    content=full_md,
                    tokens=estimate_tokens(full_md),
                    doc_date=block.doc_date or doc_date,
                    provenance=dict(block.provenance),
                    warnings=list(block.warnings),
                )
            )
            return out

        # Split wide/long lookup tables (>50 rows, e.g. Olympic medals / US states) into compact 28-row slices
        chunk_sz = _TABLE_CHUNK_ROWS
        test_md = format_table_markdown(headers, block.table_rows[:chunk_sz], meta=meta)
        if estimate_tokens(test_md) > _TABLE_MAX_CHUNK_TOKENS:
            chunk_sz = _TABLE_FALLBACK_CHUNK_ROWS
        for r_start in range(0, len(block.table_rows), chunk_sz):
            chunk_rows = block.table_rows[r_start : r_start + chunk_sz]
            r_end = r_start + len(chunk_rows)
            content = format_table_markdown(headers, chunk_rows, meta=meta)
            t_title = f"{block.title} [rows {r_start + 1}-{r_end}]"
            sid = compute_slice_id(snapshot_id, "table", pos, content)
            prov: dict[str, Any] = dict(block.provenance)
            prov["row_range"] = f"{r_start + 1}-{r_end}"
            out.append(
                StoredSlice(
                    snapshot_id=snapshot_id,
                    slice_id=sid,
                    position=pos,
                    kind="table",
                    title=t_title[:160],
                    heading_path=block.heading_path,
                    content=content,
                    tokens=estimate_tokens(content),
                    doc_date=block.doc_date or doc_date,
                    provenance=prov,
                    warnings=list(block.warnings),
                )
            )
            pos += 1
        return out

    if block.kind == "section":
        parts = _chunk_section_text(block.content)
        for idx, part in enumerate(parts):
            title = block.title if len(parts) == 1 else f"{block.title} (part {idx + 1})"
            sid = compute_slice_id(snapshot_id, "section", pos, part)
            out.append(
                StoredSlice(
                    snapshot_id=snapshot_id,
                    slice_id=sid,
                    position=pos,
                    kind="section",
                    title=title[:160],
                    heading_path=block.heading_path,
                    content=part,
                    tokens=estimate_tokens(part),
                    doc_date=block.doc_date or doc_date,
                    provenance=dict(block.provenance),
                    warnings=list(block.warnings),
                )
            )
            pos += 1
        return out

    sid = compute_slice_id(snapshot_id, block.kind, pos, block.content)
    out.append(
        StoredSlice(
            snapshot_id=snapshot_id,
            slice_id=sid,
            position=pos,
            kind=block.kind,
            title=block.title[:160],
            heading_path=block.heading_path,
            content=block.content,
            tokens=estimate_tokens(block.content),
            doc_date=block.doc_date or doc_date,
            provenance=dict(block.provenance),
            warnings=list(block.warnings),
        )
    )
    return out


def build_snapshot(
    *,
    canonical_url: str,
    requested_url: str,
    account_scope_hash: str,
    content_hash: str,
    etag: str | None,
    last_modified: str | None,
    fetched_at: float,
    status_code: int,
    used_browser: bool,
    doc: ExtractedDocument,
    extra_warnings: list[WarningItem] | None = None,
) -> StoredSnapshot:
    snap_id = compute_snapshot_id(canonical_url, account_scope_hash, content_hash)
    slices: list[StoredSlice] = []
    pos = 0
    for block in doc.blocks:
        created = _build_slices_from_block(block, snap_id, pos, doc.doc_date)
        slices.extend(created)
        pos += len(created)

    warnings = list(doc.warnings)
    if extra_warnings:
        warnings.extend(extra_warnings)
    for sl in slices:
        for w in sl.warnings:
            if not any(ew.code == w.code and ew.detail == w.detail for ew in warnings):
                warnings.append(w)

    full_tokens = estimate_tokens(doc.full_text)
    return StoredSnapshot(
        snapshot_id=snap_id,
        canonical_url=canonical_url,
        requested_url=requested_url,
        account_scope_hash=account_scope_hash,
        content_hash=content_hash,
        etag=etag,
        last_modified=last_modified,
        fetched_at=fetched_at,
        doc_date=doc.doc_date,
        title=doc.title,
        warnings=warnings,
        full_tokens=full_tokens,
        status_code=status_code,
        used_browser=used_browser,
        slices=slices,
    )


def rank_slices_for_query(
    slices: list[StoredSlice],
    query: str,
    limit: int = MAX_OUTLINE,
    *,
    alias_terms: list[str] | None = None,
) -> list[StoredSlice]:
    """Rank immutable slices by query relevance without altering their slice_id or content."""
    if not slices:
        return []
    q_tokens = _tokenize(query)
    if not q_tokens:
        return slices[:limit]

    # Expand with domain aliases at secondary weight (0.55x)
    from app.evidence.aher import expand_query_aliases

    extras = alias_terms if alias_terms is not None else expand_query_aliases(query)
    alias_phrases = [a.lower() for a in extras if len(a) >= 2]
    alias_toks: list[str] = []
    q_set = set(q_tokens)
    for a in alias_phrases:
        for t in re.findall(r"[a-z0-9]{2,}", a):
            if t not in _STOP and t not in q_set and t not in alias_toks:
                alias_toks.append(t)

    q_lower = query.lower().strip()
    phrases = [p.lower() for p in re.findall(r'"([^"]+)"', query) if len(p.strip()) >= 2]
    years = re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", query)
    numbers = [n for n in re.findall(r"\b\d+(?:\.\d+)?\b", query) if n not in years]
    wants_table = bool(re.search(r"\b(table|row|column|comparison|rate|price|balance|medal|standing|schedule|limit|registry|mibenum|size|bytes?|population|change|goals?|scored|conceded|precision|storage|numeric)\b", q_lower))
    wants_bio = bool(re.search(r"\b(born|died|birth|death|founded|launch|launched|opened|opening|namesake|architect|designer|location|headquarters|origin|biography|named\s+after)\b", q_lower))
    has_non_infobox_table = any(s.kind == "table" and "infobox" not in f"{s.title} {s.heading_path}".lower() for s in slices)
    wants_recency = bool(_RECENCY_INTENT_RE.search(q_lower)) and not any(int(y) <= 2023 for y in years)
    wants_initial = bool(_INITIAL_SERIES_RE.search(q_lower))
    wants_dissent = bool(re.search(r"\b(dissent|dissenting|concur|concurring)\b", q_lower))
    is_claim_q = bool(re.search(r"\b(does|did|is|are|back\s+the\s+claim|support|contradict|runtime|annotation|similar\s+removals)\b", q_lower))

    # Distinctive entity/row tokens (non-filler words likely to name a country, state, province, team, metric)
    _GENERIC_Q = {"medals", "bronze", "silver", "gold", "total", "population", "change", "census", "united", "states", "canadian", "summer", "olympics", "world", "cup", "goals", "scored", "conceded", "across", "table", "release", "releases", "dates", "date", "series", "newest", "latest", "two", "initial", "first", "stable", "feature", "minor", "precision", "storage", "types", "numeric", "years", "assets", "current", "inventories", "balance", "sheet", "annual", "report"}
    specific_q_toks = [t for t in q_tokens if t not in _GENERIC_Q and not t.isdigit()]

    corpus = [_tokenize(f"{s.title} {s.heading_path} {s.content}") for s in slices]
    has_terms = any(corpus)
    bm25_scores = [0.0] * len(slices)
    bm25_alias = [0.0] * len(slices)
    if has_terms:
        bm25 = BM25Okapi(corpus)
        raw = bm25.get_scores(q_tokens)
        max_raw = max((float(x) for x in raw), default=0.0)
        if max_raw > 0:
            bm25_scores = [float(x) / max_raw for x in raw]
        if alias_toks:
            raw_a = bm25.get_scores(alias_toks)
            max_a = max((float(x) for x in raw_a), default=0.0)
            if max_a > 0:
                bm25_alias = [float(x) / max_a for x in raw_a]

    scored: list[tuple[float, int, StoredSlice]] = []
    for idx, sl in enumerate(slices):
        hay_title = f"{sl.title} {sl.heading_path}".lower()
        hay_body = sl.content.lower()
        hay_all = f"{hay_title}\n{hay_body}"

        score = bm25_scores[idx] * 5.0 + bm25_alias[idx] * 2.2

        # Exact phrase / alias phrase match
        for ph in phrases:
            if ph in hay_all:
                score += 3.5
        for aph in alias_phrases:
            if len(aph) >= 4 and aph in hay_all:
                score += 1.6
            elif aph in {"gf", "ga"} and re.search(rf"\|\s*{aph}\s*\|", hay_body):
                score += 2.8
        if len(q_lower) >= 4 and q_lower in hay_all:
            score += 2.0

        # Title / heading match bonus (stronger for substantive runtime/annotations/supported-versions sections)
        title_hits = sum(1 for t in q_tokens if t in hay_title)
        score += min(3.8, title_hits * (1.3 if is_claim_q else 0.95))
        if any(kw in q_tokens and kw in hay_title for kw in ("runtime", "annotations")):
            score += 2.5
        if "supported versions" in hay_title and sl.kind == "table" and sl.tokens >= 50:
            score += 2.6
        if sl.kind == "table" and sl.tokens >= 80 and re.search(r"\b(launch\s+review|production\s+review|paid\s+plan)\b", q_lower):
            score += 2.5

        # Demote link-list navigation/TOC sections (where >=50% of lines start with '- [')
        raw_s_lines = [ln.strip() for ln in sl.content.splitlines() if ln.strip()]
        if sl.kind == "section" and raw_s_lines and sl.tokens < 140:
            link_lines = sum(1 for ln in raw_s_lines if ln.startswith("- ["))
            if link_lines / len(raw_s_lines) >= 0.5 and not re.search(r"\b(proceedings|papers|acl)\b", q_lower):
                score -= 3.0

        # Year / numeric cue bonus
        if years:
            y_hits = sum(1 for y in years if y in hay_all)
            score += y_hits * 1.1
        if numbers:
            n_hits = sum(1 for n in numbers if n in hay_all)
            score += n_hits * 0.8

        # Structured table/chart boost when query asks for structured values
        is_infobox = sl.kind == "table" and "infobox" in hay_title
        if wants_table and sl.kind == "table" and not is_infobox:
            score += 3.5 if sl.tokens >= 80 else 1.8
        elif wants_table and has_non_infobox_table and sl.kind == "section" and sl.tokens < 90:
            score -= 2.0
        elif sl.kind == "chart" and re.search(r"\b(chart|graph|plot|trend|figure)\b", q_lower):
            score += 1.5

        # Table specificity: strongly prefer tables whose rows actually contain the requested entity (e.g. France, Ukraine, Michigan, Croatia)
        if sl.kind == "table" and not is_infobox and specific_q_toks:
            spec_hits = sum(1 for t in specific_q_toks if t in hay_body)
            if spec_hits >= 1:
                score += min(4.2, spec_hits * 2.1)
        if sl.kind == "table" and title_hits >= 1 and not is_infobox and not _CHANGE_TABLE_RE.search(hay_title):
            score += 1.8

        # Infobox vs Data Table / Lead Section balance
        if is_infobox:
            if wants_table and has_non_infobox_table and not wants_bio:
                score -= 3.0
            elif not wants_table and sl.tokens > 320 and wants_bio:
                score -= 1.8
            else:
                ib_spec_hits = sum(1 for t in specific_q_toks if t in hay_body)
                if specific_q_toks and ib_spec_hits == 0:
                    score -= 1.8
                elif ib_spec_hits >= 1:
                    score += 1.1
        elif (
            not wants_table
            and sl.kind == "section"
            and sl.position <= 2
            and sl.tokens >= 60
            and not _NOISE_META_SLICE_RE.search(hay_body)
            and any(t in hay_all for t in q_tokens)
        ):
            score += 2.2
        elif sl.position <= 2 and sl.tokens >= 25 and not _NOISE_META_SLICE_RE.search(hay_body) and any(t in hay_all for t in q_tokens):
            score += 0.9

        # Demote Wikipedia language-selector noise slice if encountered
        if _NOISE_META_SLICE_RE.search(hay_body[:120]):
            score -= 4.5

        # Legal opinion role awareness: favor Majority Opinion / Syllabus over Case Summary stub / Dissenting
        if "case summary" in hay_title and sl.tokens < 95:
            score -= 4.5
        if not wants_dissent:
            if "majority opinion" in hay_title or "syllabus" in hay_title:
                score += 1.0
            elif "dissenting opinion" in hay_title:
                score -= 0.8
            elif "concurring opinion" in hay_title:
                score -= 0.3

        # Claim-verification qualifier boost (runtime/annotation/holding/exceptions)
        if is_claim_q and sl.kind == "section" and _CLAIM_QUAL_CUE_RE.search(hay_body):
            score += 0.8

        # Demote references / bibliography / match-report / qualification / future-roadmap noise unless explicitly requested
        if _LOW_SIGNAL_SECTION_RE.search(hay_title) and not re.search(r"\b(reference|citation|source|bibliography|match\s+report|qualif|alternative|future|roadmap|upcoming)\b", q_lower):
            score -= 3.5
        # Demote secondary doping/change tables unless explicitly asked
        if _CHANGE_TABLE_RE.search(hay_title) and not re.search(r"\b(change|strip|doping|reallocat|disqualif|ruling)\b", q_lower):
            score -= 2.2
        # Demote tiny navigation/version-banner/RFC-cover boilerplate (never demote real Supported Versions tables!)
        if _NAV_SLICE_RE.search(hay_all) and sl.tokens < 95 and not (sl.kind == "table" and "supported versions" in hay_title):
            score -= 3.8
        # Demote RFC cover metadata tables (single-row title/author header box)
        if sl.kind == "table" and sl.position <= 2 and sl.tokens < 60 and "rfc " in hay_title:
            score -= 3.8

        # Continuous semantic version + ISO date ordering for release/newest/LTS queries
        if wants_recency:
            iso_dates = _ISO_DATE_EXTRACT_RE.findall(hay_all)
            if iso_dates:
                newest_iso = max(f"{y}-{m}-{d}" for y, m, d in iso_dates)
                try:
                    yr_num = int(newest_iso[:4])
                    mo_num = int(newest_iso[5:7])
                    if yr_num >= 2024:
                        score += (yr_num - 2023) * 1.15 + (mo_num / 12.0) * 0.45
                    elif yr_num <= 2020:
                        score -= 1.8
                except ValueError:
                    pass
            else:
                sl_years = [int(y) for y in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", hay_all)]
                if sl.doc_date:
                    try:
                        sl_years.append(int(sl.doc_date[:4]))
                    except ValueError:
                        pass
                if sl_years:
                    my = max(sl_years)
                    if my >= 2024:
                        score += (my - 2023) * 1.0
                    elif my <= 2020:
                        score -= 1.8

            if wants_initial:
                semvers = [(int(m.group(1)), int(m.group(2)), int(m.group(3)) if m.group(3) is not None else -1) for m in _SEMVER_RE.finditer(hay_title)]
                if semvers:
                    maj, min_, pat = max(semvers)
                    if pat == 0:
                        score += 1.6  # Initial .0 release of a major/minor series
                    elif pat > 0:
                        score -= 0.4
                    score += min(1.5, (maj * 0.05) + (min_ * 0.02))
                if "minor revisions" in hay_title and not re.search(r"\bminor\s+revisions?\b|\bpatch\b", q_lower):
                    score -= 0.9
                if _PRERELEASE_RE.search(hay_title) and not _PRERELEASE_RE.search(q_lower):
                    score -= 1.8

        scored.append((score, sl.position, sl))

    # Sort best score first, break ties deterministically by document position
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:limit]]


def _clamp_title(text: str, max_len: int) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1].rstrip() + "…"


def format_outline_title(sl: StoredSlice, query: str, max_len: int = 180) -> str:
    """Build a compact, query-aware preview title for /inspect WITHOUT altering slice_id or content."""
    base = " ".join((sl.title or sl.kind.title()).split())
    q_tokens = _tokenize(query)

    if sl.kind == "table":
        lines = [ln.strip() for ln in sl.content.splitlines() if ln.strip().startswith("|")]
        if lines:
            hdr_cells = [c.strip() for c in lines[0].strip("|").split("|") if c.strip()]
            # Deduplicate repeated spanning header cells
            cols: list[str] = []
            for hc in hdr_cells:
                if hc and (not cols or cols[-1].lower() != hc.lower()):
                    cols.append(hc)
            data_lines = [ln for ln in lines[1:] if not re.match(r"^\|\s*[-:|\s]+\|$", ln)]
            row_labels: list[str] = []
            matched_labels: list[str] = []
            q_set = set(q_tokens)
            for ln in data_lines:
                cells = [c.strip() for c in ln.strip("|").split("|")]
                # Skip numeric rank columns (e.g. col 0 = "1", "2", "3") to pick real entity labels
                lbl = next((c for c in cells if c and not re.fullmatch(r"[\d.,#−+-]+%?", c)), "")
                if not lbl:
                    lbl = next((c for c in cells if c), "")
                lbl = lbl[:32]
                if lbl and lbl not in row_labels:
                    row_labels.append(lbl)
                # Also scan ALL cells in the row for query-matching entity names (e.g. France, Michigan, Croatia)
                if q_set:
                    for cell in cells:
                        cl = cell.lower()
                        if cl and any(t in cl for t in q_set) and not re.fullmatch(r"[\d.,#−+-]+%?", cell):
                            cl_lbl = cell[:32]
                            if cl_lbl not in matched_labels:
                                matched_labels.append(cl_lbl)
                                break
            if matched_labels:
                rest = [r for r in row_labels if r not in matched_labels]
                picked_rows = (matched_labels + rest)[:5]
            else:
                picked_rows = row_labels[:5]
            parts = [base]
            if cols:
                parts.append(", ".join(cols[:5]))
            if picked_rows:
                parts.append(", ".join(picked_rows))
            return _clamp_title(" | ".join(parts), max_len)
        return _clamp_title(base, max_len)

    if sl.kind == "chart":
        excerpt = " ".join(sl.content.split())[:100]
        return _clamp_title(f"{base} — {excerpt}" if excerpt else base, max_len)

    # Section: pick the sentence/line with the highest query token overlap + claim qualifier cue
    raw_lines = [ln.strip() for ln in sl.content.splitlines() if ln.strip()]
    candidates: list[str] = []
    for ln in raw_lines:
        for sent in re.split(r"(?<=[.!?])\s+", ln):
            st = sent.strip()
            if len(st) >= 12:
                candidates.append(st)
    if not candidates and raw_lines:
        candidates = raw_lines

    best_excerpt = ""
    if candidates:
        if q_tokens:
            q_set = set(q_tokens)
            is_claim = bool(re.search(r"\b(does|did|is|are|claim|runtime|annotation|similar|back)\b", (query or "").lower()))
            best_score = -1.0
            for cand in candidates[:48]:
                c_toks = set(_tokenize(cand))
                overlap = float(len(q_set & c_toks))
                if is_claim and _CLAIM_QUAL_CUE_RE.search(cand):
                    overlap += 0.65
                if overlap > best_score:
                    best_score = overlap
                    best_excerpt = cand
        else:
            best_excerpt = candidates[0]

    if best_excerpt:
        return _clamp_title(f"{base} — {best_excerpt}", max_len)
    return _clamp_title(base, max_len)
