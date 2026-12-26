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
_TABLE_CHUNK_ROWS = 20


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

    if block.kind == "table" and block.table_rows and len(block.table_rows) > _TABLE_CHUNK_ROWS:
        headers = block.table_header or []
        meta = block.table_meta
        for r_start in range(0, len(block.table_rows), _TABLE_CHUNK_ROWS):
            chunk_rows = block.table_rows[r_start : r_start + _TABLE_CHUNK_ROWS]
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


def rank_slices_for_query(slices: list[StoredSlice], query: str, limit: int = MAX_OUTLINE) -> list[StoredSlice]:
    """Rank immutable slices by query relevance without altering their slice_id or content."""
    if not slices:
        return []
    q_tokens = _tokenize(query)
    if not q_tokens:
        return slices[:limit]

    q_lower = query.lower().strip()
    phrases = [p.lower() for p in re.findall(r'"([^"]+)"', query) if len(p.strip()) >= 2]
    years = re.findall(r"\b(?:19|20)\d{2}\b", query)
    numbers = [n for n in re.findall(r"\b\d+(?:\.\d+)?\b", query) if n not in years]
    wants_table = bool(re.search(r"\b(table|row|column|comparison|rate|price|balance|medal|standing|schedule|limit|registry|mibenum|size|bytes?)\b", q_lower))

    corpus = [_tokenize(f"{s.title} {s.heading_path} {s.content}") for s in slices]
    has_terms = any(corpus)
    bm25_scores = [0.0] * len(slices)
    if has_terms:
        bm25 = BM25Okapi(corpus)
        raw = bm25.get_scores(q_tokens)
        max_raw = max((float(x) for x in raw), default=0.0)
        if max_raw > 0:
            bm25_scores = [float(x) / max_raw for x in raw]

    scored: list[tuple[float, int, StoredSlice]] = []
    for idx, sl in enumerate(slices):
        hay_title = f"{sl.title} {sl.heading_path}".lower()
        hay_body = sl.content.lower()
        hay_all = f"{hay_title}\n{hay_body}"

        score = bm25_scores[idx] * 5.0

        # Exact phrase / query match
        for ph in phrases:
            if ph in hay_all:
                score += 3.5
        if len(q_lower) >= 4 and q_lower in hay_all:
            score += 2.0

        # Title / heading match bonus
        title_hits = sum(1 for t in q_tokens if t in hay_title)
        score += min(3.0, title_hits * 0.9)

        # Year / numeric cue bonus
        if years:
            y_hits = sum(1 for y in years if y in hay_all)
            score += y_hits * 1.1
        if numbers:
            n_hits = sum(1 for n in numbers if n in hay_all)
            score += n_hits * 0.8

        # Structured table/chart boost when query asks for structured values
        if wants_table and sl.kind == "table":
            score += 1.4
        elif sl.kind == "chart" and re.search(r"\b(chart|graph|plot|trend|figure)\b", q_lower):
            score += 1.5

        scored.append((score, sl.position, sl))

    # Sort best score first, break ties deterministically by document position
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:limit]]
