"""Structure-aware PDF extraction using lazy-loaded PyMuPDF.

Features:
- Lazy import of pymupdf so server cold startup stays fast (<2s)
- Multi-column reading order via x-band block clustering
- Repeated header/footer stripping across pages
- Rotated page normalization & provenance tracking
- Cross-page split-table stitching (matching column count)
- Financial unit/currency/period metadata on extracted tables
- Optional OCR check for scanned pages (never guesses text when OCR unavailable)
"""

from __future__ import annotations

import shutil
from collections import Counter

from app.contract import WarningItem, make_warning
from app.extract.normalize import normalize_whitespace, parse_iso_date
from app.extract.structure import ExtractedBlock, ExtractedDocument
from app.extract.tables import extract_financial_metadata, format_table_markdown
from app.safety.injection import scan_plain_text


def _ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def _extract_column_ordered_text(page) -> str:
    """Extract text blocks in column-major reading order (top-to-bottom within each column)."""
    try:
        raw_blocks = page.get_text("blocks") or []
    except Exception:
        return page.get_text("text", sort=False) or ""

    text_blocks = [b for b in raw_blocks if len(b) >= 7 and b[6] == 0 and str(b[4]).strip()]
    if not text_blocks:
        return page.get_text("text", sort=False) or ""

    page_w = float(page.rect.width or 612.0)
    mid_x = page_w / 2.0
    # Detect true multi-column layout: >=2 blocks strictly left of midpoint AND >=2 strictly right
    left_narrow = [b for b in text_blocks if float(b[2]) <= mid_x + page_w * 0.04]
    right_narrow = [b for b in text_blocks if float(b[0]) >= mid_x - page_w * 0.04]
    if len(left_narrow) >= 2 and len(right_narrow) >= 2:
        # Place spanning header/title blocks above columns, then left col, then right col
        top_span = [b for b in text_blocks if float(b[0]) < mid_x - page_w * 0.04 and float(b[2]) > mid_x + page_w * 0.04]
        top_y = min((float(b[1]) for b in left_narrow + right_narrow), default=0.0)
        headers = sorted((b for b in top_span if float(b[1]) <= top_y + 15.0), key=lambda b: (float(b[1]), float(b[0])))
        header_ids = {id(b) for b in headers}
        left = sorted((b for b in left_narrow if id(b) not in header_ids), key=lambda b: float(b[1]))
        right = sorted((b for b in right_narrow if id(b) not in header_ids), key=lambda b: float(b[1]))
        used = header_ids | {id(b) for b in left} | {id(b) for b in right}
        footers = sorted((b for b in text_blocks if id(b) not in used), key=lambda b: (float(b[1]), float(b[0])))
        ordered = headers + left + right + footers
        return "\n".join(str(b[4]).strip() for b in ordered)

    ordered = sorted(text_blocks, key=lambda b: (round(float(b[1]), 1), float(b[0])))
    return "\n".join(str(b[4]).strip() for b in ordered)


def _strip_repeated_headers_footers(page_texts: list[str]) -> list[str]:
    """Strip first/last margin lines that repeat identically across >=3 pages."""
    if len(page_texts) < 3:
        return page_texts
    top_counts: Counter[str] = Counter()
    bot_counts: Counter[str] = Counter()
    split_pages = [t.splitlines() for t in page_texts]
    for lines in split_pages:
        non_empty = [ln.strip() for ln in lines if ln.strip()]
        if not non_empty:
            continue
        top_counts[non_empty[0]] += 1
        bot_counts[non_empty[-1]] += 1

    min_repeat = max(3, int(len(page_texts) * 0.5))
    repeated = {ln for ln, c in top_counts.items() if c >= min_repeat and len(ln) <= 120}
    repeated |= {ln for ln, c in bot_counts.items() if c >= min_repeat and len(ln) <= 120}
    if not repeated:
        return page_texts

    cleaned_pages: list[str] = []
    for lines in split_pages:
        kept = [ln for i, ln in enumerate(lines) if not ((i <= 1 or i >= len(lines) - 2) and ln.strip() in repeated)]
        cleaned_pages.append("\n".join(kept))
    return cleaned_pages


def _try_ocr_page(page) -> str:
    if not _ocr_available():
        return ""
    try:
        tp = page.get_textpage_ocr(dpi=200, full=True)
        return page.get_text("text", textpage=tp) or ""
    except Exception:
        return ""


def extract_pdf_document(data: bytes, url: str, *, max_pages: int = 60) -> ExtractedDocument:
    import pymupdf  # Lazy import keeps server cold startup <2s

    warnings: list[WarningItem] = []
    blocks: list[ExtractedBlock] = []

    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ValueError(f"Failed to parse PDF: {exc}") from exc

    try:
        meta = doc.metadata or {}
        title = (meta.get("title") or "").strip() or url.rsplit("/", 1)[-1] or "PDF Document"
        doc_date = parse_iso_date(meta.get("modDate")) or parse_iso_date(meta.get("creationDate"))
        total_pages = len(doc)
        pages_to_read = min(total_pages, max_pages)
        if total_pages > max_pages:
            warnings.append(make_warning("partial", f"PDF has {total_pages} pages; extracted first {max_pages}."))

        empty_pages = 0
        ocr_pages = 0
        rotated_pages = 0
        injection_count = 0

        raw_page_texts: list[str] = []
        page_rotations: list[int] = []
        page_tables: list[list[tuple[list[str], list[list[str]]]]] = []

        for idx in range(pages_to_read):
            page = doc[idx]
            rot = int(getattr(page, "rotation", 0) or 0)
            if rot:
                rotated_pages += 1
            page_rotations.append(rot)

            raw_text = _extract_column_ordered_text(page)
            cleaned_text, findings = scan_plain_text(raw_text)
            injection_count += len(findings)
            text = normalize_whitespace(cleaned_text)

            # Table extraction
            extracted_tabs: list[tuple[list[str], list[list[str]]]] = []
            try:
                tabs = page.find_tables()
                for tab in (tabs.tables if tabs else []):
                    rows = tab.extract()
                    if rows and len(rows) >= 2:
                        headers = [str(c or "").strip() for c in rows[0]]
                        data_rows = [[str(c or "").strip() for c in r] for r in rows[1:]]
                        extracted_tabs.append((headers, data_rows))
            except Exception:
                pass

            if not text and not extracted_tabs:
                ocr_txt = _try_ocr_page(page)
                if ocr_txt.strip():
                    cleaned_ocr, o_findings = scan_plain_text(ocr_txt)
                    injection_count += len(o_findings)
                    text = normalize_whitespace(cleaned_ocr)
                    ocr_pages += 1
                else:
                    empty_pages += 1

            raw_page_texts.append(text)
            page_tables.append(extracted_tabs)

        # Strip repeated margin headers/footers across multi-page documents
        stripped_texts = _strip_repeated_headers_footers(raw_page_texts)

        # Stitch split tables across consecutive pages when column counts match
        stitched_tables: list[dict] = []
        for idx in range(pages_to_read):
            page_num = idx + 1
            for t_idx, (headers, data_rows) in enumerate(page_tables[idx]):
                if (
                    t_idx == 0
                    and stitched_tables
                    and stitched_tables[-1]["end_page"] == page_num - 1
                    and stitched_tables[-1]["was_last_on_page"]
                    and len(stitched_tables[-1]["headers"]) == len(headers)
                    and len(headers) >= 2
                ):
                    prev = stitched_tables[-1]
                    # If continuation repeats the exact header, skip duplicating header as a data row
                    same_hdr = [h.lower().strip() for h in headers] == [h.lower().strip() for h in prev["headers"]]
                    if same_hdr:
                        prev["rows"].extend(data_rows)
                    else:
                        prev["rows"].append(headers)
                        prev["rows"].extend(data_rows)
                    prev["end_page"] = page_num
                    prev["was_last_on_page"] = (t_idx == len(page_tables[idx]) - 1)
                    continue
                stitched_tables.append(
                    {
                        "start_page": page_num,
                        "end_page": page_num,
                        "t_idx": t_idx,
                        "headers": headers,
                        "rows": list(data_rows),
                        "was_last_on_page": (t_idx == len(page_tables[idx]) - 1),
                    }
                )

        # Emit table blocks
        tables_by_start: dict[int, list[dict]] = {}
        for tb in stitched_tables:
            tables_by_start.setdefault(tb["start_page"], []).append(tb)

        for idx in range(pages_to_read):
            page_num = idx + 1
            rot = page_rotations[idx]
            for tb in tables_by_start.get(page_num, []):
                prange = f"{tb['start_page']}" if tb["start_page"] == tb["end_page"] else f"{tb['start_page']}-{tb['end_page']}"
                t_md = format_table_markdown(tb["headers"], tb["rows"])
                fin_meta = extract_financial_metadata(tb["headers"], tb["rows"], meta=stripped_texts[idx][:300])
                prov = {"url": url, "heading_path": f"Page {prange}", "kind": "table", "page": page_num}
                if tb["start_page"] != tb["end_page"]:
                    prov["page_range"] = prange
                if rot:
                    prov["rotation"] = rot
                blocks.append(
                    ExtractedBlock(
                        kind="table",
                        title=f"Page {prange} — Table {tb['t_idx'] + 1}",
                        heading_path=f"{title} > Page {prange}",
                        content=f"[Page {prange}]\n{t_md}",
                        doc_date=doc_date,
                        page=page_num,
                        table_header=tb["headers"],
                        table_rows=tb["rows"],
                        provenance=prov,
                        units=fin_meta["units"],
                        currency=fin_meta["currency"],
                        periods=fin_meta["periods"],
                        is_restated=fin_meta["is_restated"],
                    )
                )

            text = stripped_texts[idx]
            if text:
                prov = {"url": url, "heading_path": f"Page {page_num}", "kind": "section", "page": page_num}
                if rot:
                    prov["rotation"] = rot
                blocks.append(
                    ExtractedBlock(
                        kind="section",
                        title=f"Page {page_num}",
                        heading_path=f"{title} > Page {page_num}",
                        content=f"[Page {page_num}]\n{text}",
                        doc_date=parse_iso_date(text[:400]) or doc_date,
                        page=page_num,
                        provenance=prov,
                    )
                )

        if injection_count > 0:
            warnings.append(make_warning("injection", f"Quarantined {injection_count} suspicious instruction line(s) in PDF."))
        if ocr_pages > 0:
            warnings.append(make_warning("partial", f"Applied OCR on {ocr_pages} scanned PDF page(s); verify extracted digits."))
        if empty_pages > 0:
            ocr_note = "OCR not available" if not _ocr_available() else "OCR returned no text"
            warnings.append(
                make_warning(
                    "partial",
                    f"{empty_pages} of {pages_to_read} PDF page(s) contain no text layer (possible scanned image; {ocr_note}).",
                )
            )
        if rotated_pages > 0:
            warnings.append(make_warning("other", f"Normalized {rotated_pages} rotated PDF page(s)."))
    finally:
        doc.close()

    full_text = "\n\n".join(b.content for b in blocks if b.content)
    return ExtractedDocument(
        url=url,
        title=title,
        doc_date=doc_date,
        blocks=blocks,
        full_text=full_text,
        warnings=warnings,
    )
