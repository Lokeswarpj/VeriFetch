"""Semantic HTML table extractor supporting rowspan/colspan, multi-row headers, units & footnotes."""

from __future__ import annotations

import re

from bs4 import Tag

_UNIT_NOTE_RE = re.compile(
    r"(in\s+(?:thousands|millions|billions)|dollars?\s+in\s+\w+|\$\s*in\s+\w+|%|per\s+cent|usd|eur|gbp|gib|mib|kb|mb|gb|bytes?|weeks?)",
    re.I,
)


def _cell_text(cell: Tag) -> str:
    return " ".join(cell.get_text(" ", strip=True).split())


def expand_table_grid(table: Tag) -> tuple[list[list[str]], int]:
    """Expand an HTML table into a rectangular grid honoring rowspan and colspan."""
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

    # Check immediate previous sibling for unit note (e.g. "(In millions, except per share data)")
    prev = table.find_previous_sibling(["p", "div", "span", "em", "small"])
    if prev is not None:
        ptxt = _cell_text(prev)
        if len(ptxt) <= 220 and _UNIT_NOTE_RE.search(ptxt):
            meta_parts.append(ptxt)

    # Check tfoot
    tfoot = table.find("tfoot")
    if tfoot is not None:
        ftxt = _cell_text(tfoot)
        if ftxt:
            footnotes.append(ftxt)

    # Check immediate next sibling for footnote
    nxt = table.find_next_sibling(["p", "div", "small", "figcaption"])
    if nxt is not None:
        ntxt = _cell_text(nxt)
        if len(ntxt) <= 350 and re.match(r"^(\*|†|‡|note\b|source\b|footnote\b|\d+[\.\)])", ntxt, re.I):
            footnotes.append(ntxt)

    return title, " | ".join(meta_parts), " | ".join(footnotes)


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
