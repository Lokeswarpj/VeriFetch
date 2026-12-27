"""Semantic HTML table extractor supporting rowspan/colspan, multi-row headers, nested tables, units & footnotes."""

from __future__ import annotations

import re
from typing import Any

from bs4 import Tag

_UNIT_NOTE_RE = re.compile(
    r"(in\s+(?:thousands|millions|billions)|dollars?\s+in\s+\w+|\$\s*in\s+\w+|"
    r"percentage\s+points?|\bpp\b|\bbps\b|basis\s+points?|%|per\s+cent|"
    r"usd|eur|gbp|jpy|cad|gib|mib|kb|mb|gb|bytes?|weeks?|days?|months?|mwh|kwh)",
    re.I,
)
_SCALE_RE = re.compile(r"\b(?:in\s+)?(thousands|millions|billions|trillions)\b", re.I)
_CURRENCY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("USD", re.compile(r"(\bUSD\b|\bUS\s*dollars?\b|\$)", re.I)),
    ("EUR", re.compile(r"(\bEUR\b|\beuros?\b|€)", re.I)),
    ("GBP", re.compile(r"(\bGBP\b|\bpounds?\s+sterling\b|£)", re.I)),
    ("JPY", re.compile(r"(\bJPY\b|\byen\b|¥)", re.I)),
    ("CAD", re.compile(r"(\bCAD\b|C\$)", re.I)),
]
_PERIOD_RE = re.compile(
    r"\b(?:FY\s*(?:19|20)\d{2}|Q[1-4]\s*(?:19|20)\d{2}|"
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+(?:19|20)\d{2}|"
    r"(?:19|20)\d{2})\b",
    re.I,
)
_RESTATED_RE = re.compile(r"\b(restated|as\s+revised|revised|reclassified|adjusted\s+for)\b", re.I)
_PAREN_NEG_RE = re.compile(r"^\s*\$?\s*\((\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)\)\s*%?\s*$")
_PLAIN_NUM_RE = re.compile(r"^\s*[$€£¥]?\s*(-?\d{1,3}(?:,\d{3})*(?:\.\d+)?|-?\d+(?:\.\d+)?)\s*%?\s*$")
_TOTAL_ROW_RE = re.compile(r"^\s*(total|net\s+income|net\s+assets|subtotal|grand\s+total|totals)\b", re.I)


def _cell_text(cell: Tag) -> str:
    # Flatten nested tables safely inside a single cell using "; " so outer column alignment is never corrupted
    if cell.find("table") is not None:
        parts: list[str] = []
        for child in cell.descendants:
            if isinstance(child, Tag) and child.name == "tr":
                row_vals = [
                    " ".join(sub.get_text(" ", strip=True).split())
                    for sub in child.find_all(["th", "td"], recursive=False)
                ]
                joined = " / ".join(v for v in row_vals if v)
                if joined:
                    parts.append(joined)
        if parts:
            return "; ".join(parts)
    return " ".join(cell.get_text(" ", strip=True).split())


def parse_numeric_cell(value: str) -> float | None:
    """Parse a financial/table cell into a signed float while recognizing parenthetical negatives."""
    if not value:
        return None
    s = value.strip()
    m_neg = _PAREN_NEG_RE.match(s)
    if m_neg:
        try:
            return -float(m_neg.group(1).replace(",", ""))
        except ValueError:
            return None
    m_pos = _PLAIN_NUM_RE.match(s)
    if m_pos:
        try:
            return float(m_pos.group(1).replace(",", ""))
        except ValueError:
            return None
    return None


def expand_table_grid(table: Tag) -> tuple[list[list[str]], int]:
    """Expand an HTML table into a rectangular grid honoring rowspan, colspan, missing cells, and nested tables."""
    rows_tags = table.find_all("tr")
    if not rows_tags:
        return [], 0

    grid: list[list[str | None]] = []
    header_rows = 0
    thead = table.find("thead")
    thead_trs = set(id(tr) for tr in thead.find_all("tr")) if thead else set()

    for r_idx, tr in enumerate(rows_tags):
        # Ignore nested table rows inside layout/inner tables
        if tr.find_parent("table") is not table:
            continue
        while len(grid) <= r_idx:
            grid.append([])
        cells = tr.find_all(["th", "td"], recursive=False)
        if not cells:
            cells = [c for c in tr.find_all(["th", "td"]) if c.find_parent("tr") is tr]
        if not cells:
            continue
        if id(tr) in thead_trs or all(c.name == "th" for c in cells):
            if r_idx == header_rows:
                header_rows += 1

        c_idx = 0
        for cell in cells:
            while c_idx < len(grid[r_idx]) and grid[r_idx][c_idx] is not None:
                c_idx += 1
            text = _cell_text(cell)
            try:
                rowspan = max(1, min(30, int(cell.get("rowspan") or 1)))
            except ValueError:
                rowspan = 1
            try:
                colspan = max(1, min(30, int(cell.get("colspan") or 1)))
            except ValueError:
                colspan = 1

            for dr in range(rowspan):
                while len(grid) <= r_idx + dr:
                    grid.append([])
                row = grid[r_idx + dr]
                while len(row) < c_idx + colspan:
                    row.append(None)
                for dc in range(colspan):
                    if row[c_idx + dc] is None:
                        row[c_idx + dc] = text
            c_idx += colspan

    max_cols = max((len(r) for r in grid), default=0)
    normalized: list[list[str]] = []
    for r in grid:
        if not any(v for v in r):
            continue
        padded = [(v if v is not None else "") for v in r] + [""] * (max_cols - len(r))
        normalized.append(padded)
    return normalized, min(header_rows, max(0, len(normalized) - 1))


def build_headers(grid: list[list[str]], header_rows: int) -> tuple[list[str], list[list[str]]]:
    """Combine multi-row headers into unambiguous column labels."""
    if not grid:
        return [], []
    if header_rows == 0:
        header_rows = 1 if len(grid) >= 2 else 0
    if header_rows == 0:
        return [], grid

    cols = len(grid[0])
    combined: list[str] = []
    for c in range(cols):
        parts: list[str] = []
        for r in range(header_rows):
            val = grid[r][c].strip()
            if val and (not parts or parts[-1].lower() != val.lower()):
                parts.append(val)
        combined.append(" / ".join(parts) if parts else f"Col {c + 1}")
    return combined, grid[header_rows:]


def extract_table_context(table: Tag) -> tuple[str, str, str]:
    """Return (caption_title, units_note, footnotes_text)."""
    caption_el = table.find("caption")
    caption = _cell_text(caption_el) if caption_el else ""
    aria = (table.get("aria-label") or "").strip()
    title = caption or aria

    meta_parts: list[str] = []
    footnotes: list[str] = []

    # Check immediate previous sibling for table title ("Table 8.2. Numeric Types") or unit note
    prev = table.find_previous_sibling(["p", "div", "span", "em", "small", "h4", "h5", "h6"])
    if prev is not None:
        ptxt = _cell_text(prev)
        if not title and ptxt and len(ptxt) <= 140 and (
            re.match(r"^table\s+[\dA-Za-z]+(?:[.\-]\d+)*\b", ptxt, re.I)
            or prev.name in {"h4", "h5", "h6"}
        ):
            title = ptxt
        elif len(ptxt) <= 220 and _UNIT_NOTE_RE.search(ptxt):
            meta_parts.append(ptxt)
        # Check one sibling further up for unit note if prev was a Table caption
        prev2 = prev.find_previous_sibling(["p", "div", "span", "em", "small"])
        if prev2 is not None and not meta_parts:
            p2txt = _cell_text(prev2)
            if len(p2txt) <= 220 and _UNIT_NOTE_RE.search(p2txt):
                meta_parts.append(p2txt)

    # Check tfoot
    tfoot = table.find("tfoot")
    if tfoot is not None:
        ftxt = _cell_text(tfoot)
        if ftxt:
            footnotes.append(ftxt)

    # Check immediate next siblings (up to 2) for footnotes / sources
    cur = table
    for _ in range(2):
        nxt = cur.find_next_sibling(["p", "div", "small", "figcaption"])
        if nxt is None:
            break
        ntxt = _cell_text(nxt)
        if len(ntxt) <= 350 and re.match(r"^(\*|†|‡|note\b|source\b|footnote\b|\[\d+\]|\(\d+\)|\d+[\.\)])", ntxt, re.I):
            footnotes.append(ntxt)
            cur = nxt
        else:
            break

    return title, " | ".join(meta_parts), " | ".join(footnotes)


def extract_financial_metadata(
    headers: list[str],
    rows: list[list[str]],
    meta: str = "",
    footnotes: str = "",
) -> dict[str, Any]:
    """Detect units, scale, currency, fiscal/calendar periods, restated markers & negative cell count."""
    header_blob = " ".join(headers)
    ctx_blob = " ".join(part for part in (meta, header_blob, footnotes) if part)

    units = ""
    scale_m = _SCALE_RE.search(ctx_blob)
    if scale_m:
        units = f"in {scale_m.group(1).lower()}"
    elif "%" in ctx_blob or "percent" in ctx_blob.lower():
        units = "percent"
    elif "percentage point" in ctx_blob.lower():
        units = "percentage points"
    else:
        u_m = _UNIT_NOTE_RE.search(ctx_blob)
        if u_m:
            units = u_m.group(0).strip().lower()

    currency = ""
    sample_cells = " ".join(c for r in rows[:10] for c in r[:6])
    curr_blob = f"{ctx_blob} {sample_cells}"
    for code, pat in _CURRENCY_PATTERNS:
        if pat.search(curr_blob):
            currency = code
            break

    periods: list[str] = []
    seen_p: set[str] = set()
    for m in _PERIOD_RE.finditer(f"{header_blob} {meta}"):
        p = " ".join(m.group(0).split())
        if p.lower() not in seen_p:
            seen_p.add(p.lower())
            periods.append(p)

    is_restated = bool(_RESTATED_RE.search(f"{ctx_blob} {sample_cells}"))
    negative_cells = sum(
        1 for r in rows for c in r if _PAREN_NEG_RE.match(c.strip())
    )
    return {
        "units": units,
        "currency": currency,
        "periods": periods[:12],
        "is_restated": is_restated,
        "negative_cells": negative_cells,
    }


def format_table_markdown(headers: list[str], rows: list[list[str]], meta: str = "", footnotes: str = "") -> str:
    lines: list[str] = []
    if meta:
        lines.append(f"Units/Note: {meta}")
    if headers:
        lines.append("| " + " | ".join(h.replace("|", "\\|") for h in headers) + " |")
        lines.append("| " + " | ".join("---" for _ in headers) + " |")
    for row in rows:
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |")
    if footnotes:
        lines.append(f"Footnote: {footnotes}")
    return "\n".join(lines)


def slice_table_rows(
    headers: list[str],
    rows: list[list[str]],
    query_tokens: list[str] | set[str],
    meta: str = "",
    footnotes: str = "",
    *,
    max_rows: int = 12,
    include_totals: bool = True,
) -> tuple[str, list[int]]:
    """Select the smallest coherent subset of table rows matching query_tokens while preserving headers/units/footnotes."""
    if not rows:
        return format_table_markdown(headers, [], meta=meta, footnotes=footnotes), []
    q_set = {t.lower() for t in query_tokens if t}
    if not q_set or len(rows) <= max_rows:
        return format_table_markdown(headers, rows, meta=meta, footnotes=footnotes), list(range(len(rows)))

    scored: list[tuple[int, int]] = []
    for idx, row in enumerate(rows):
        rtok = set(re.findall(r"[a-z0-9]{2,}", " ".join(row).lower()))
        overlap = len(q_set & rtok)
        if overlap > 0:
            scored.append((overlap, idx))

    if not scored:
        picked = list(range(min(max_rows, len(rows))))
    else:
        scored.sort(key=lambda x: (-x[0], x[1]))
        picked_set = {idx for _, idx in scored[:max_rows]}
        if include_totals:
            for idx, row in enumerate(rows):
                if len(picked_set) >= max_rows + 2:
                    break
                if row and _TOTAL_ROW_RE.search(row[0]):
                    picked_set.add(idx)
        picked = sorted(picked_set)

    selected_rows = [rows[i] for i in picked]
    return format_table_markdown(headers, selected_rows, meta=meta, footnotes=footnotes), picked
