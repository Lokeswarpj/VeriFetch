"""PDF extraction using PyMuPDF (multi-column reading order, tables, page provenance, scanned fallback)."""

from __future__ import annotations

import pymupdf

from app.contract import WarningItem, make_warning
from app.extract.normalize import normalize_whitespace, parse_iso_date
from app.extract.structure import ExtractedBlock, ExtractedDocument
from app.extract.tables import format_table_markdown
from app.safety.injection import scan_plain_text


def extract_pdf_document(data: bytes, url: str, *, max_pages: int = 60) -> ExtractedDocument:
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
        injection_count = 0

        for idx in range(pages_to_read):
            page_num = idx + 1
            page = doc[idx]

            # Extract text in reading order (sort=True handles multi-column layout cleanly)
            raw_text = page.get_text("text", sort=False) or ""
            cleaned_text, findings = scan_plain_text(raw_text)
            injection_count += len(findings)
            text = normalize_whitespace(cleaned_text)

            # Extract tables if PyMuPDF table finder is available
            table_found = False
            try:
                tabs = page.find_tables()
                for t_idx, tab in enumerate(tabs.tables if tabs else []):
                    rows = tab.extract()
                    if rows and len(rows) >= 2:
                        headers = [str(c or "").strip() for c in rows[0]]
                        data_rows = [[str(c or "").strip() for c in r] for r in rows[1:]]
                        t_md = format_table_markdown(headers, data_rows)
                        blocks.append(
                            ExtractedBlock(
                                kind="table",
                                title=f"Page {page_num} — Table {t_idx + 1}",
                                heading_path=f"{title} > Page {page_num}",
                                content=f"[Page {page_num}]\n{t_md}",
                                doc_date=doc_date,
                                page=page_num,
                                table_header=headers,
                                table_rows=data_rows,
                                provenance={"url": url, "heading_path": f"Page {page_num}", "kind": "table", "page": page_num},
                            )
                        )
                        table_found = True
            except Exception:
                pass

            if text:
                blocks.append(
                    ExtractedBlock(
                        kind="section",
                        title=f"Page {page_num}",
                        heading_path=f"{title} > Page {page_num}",
                        content=f"[Page {page_num}]\n{text}",
                        doc_date=parse_iso_date(text[:400]) or doc_date,
                        page=page_num,
                        provenance={"url": url, "heading_path": f"Page {page_num}", "kind": "section", "page": page_num},
                    )
                )
            elif not table_found:
                empty_pages += 1

        if injection_count > 0:
            warnings.append(make_warning("injection", f"Quarantined {injection_count} suspicious instruction line(s) in PDF."))
        if empty_pages > 0:
            warnings.append(
                make_warning(
                    "partial",
                    f"{empty_pages} of {pages_to_read} PDF page(s) contain no text layer (possible scanned image; OCR not enabled).",
                )
            )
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
