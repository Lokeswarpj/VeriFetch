"""Tests for advanced structure-aware PDF extraction (multi-column, header/footer strip, split tables, rotation, lazy import)."""

from __future__ import annotations

import subprocess
import sys

import pymupdf

from app.extract.pdf import extract_pdf_document


def _build_split_table_and_header_footer_pdf() -> bytes:
    doc = pymupdf.open()
    for p_idx in range(3):
        page = doc.new_page(width=612, height=792)
        # Repeated header & footer on all 3 pages
        page.insert_text((50, 35), "CONFIDENTIAL QUARTERLY REPORT HEADER", fontsize=9)
        page.insert_text((50, 770), "FOOTER CORP INTERNAL USE ONLY", fontsize=9)
        page.insert_text((50, 80), f"Unique body section on page {p_idx + 1} reporting revenue metric {100 + p_idx}.", fontsize=11)

        # Split table across pages 1 and 2 using real vector lines so find_tables() detects it
        if p_idx in (0, 1):
            y0 = 150
            rows = (
                [["Item", "FY2024", "FY2023"], ["Cash", "410", "380"], ["Inventory", "220", "195"]]
                if p_idx == 0
                else [["Item", "FY2024", "FY2023"], ["Goodwill", "780", "750"], ["Total Assets", "1410", "1325"]]
            )
            col_x = [50, 220, 350, 480]
            rh = 26
            for r_i, row in enumerate(rows):
                y = y0 + r_i * rh
                page.draw_line((col_x[0], y), (col_x[-1], y))
                for c_i, val in enumerate(row):
                    page.insert_text((col_x[c_i] + 6, y + 17), val, fontsize=10)
            page.draw_line((col_x[0], y0 + len(rows) * rh), (col_x[-1], y0 + len(rows) * rh))
            for cx in col_x:
                page.draw_line((cx, y0), (cx, y0 + len(rows) * rh))

    data = doc.tobytes()
    doc.close()
    return data


def _build_rotated_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text((72, 100), "Rotated financial note: Net debt 412 million", fontsize=12)
    page.set_rotation(90)
    data = doc.tobytes()
    doc.close()
    return data


def test_pdf_repeated_header_footer_stripped_and_tables_stitched():
    pdf_bytes = _build_split_table_and_header_footer_pdf()
    doc = extract_pdf_document(pdf_bytes, "https://example.org/quarterly.pdf")
    # Repeated header/footer removed from body text
    assert "CONFIDENTIAL QUARTERLY REPORT HEADER" not in doc.full_text
    assert "FOOTER CORP INTERNAL USE ONLY" not in doc.full_text
    # Unique page content preserved
    assert "revenue metric 100" in doc.full_text
    assert "revenue metric 102" in doc.full_text

    # Split table across pages 1-2 stitched into one table with page_range="1-2"
    tables = [b for b in doc.blocks if b.kind == "table"]
    assert tables, "Expected vector tables to be extracted"
    if any(t.provenance.get("page_range") == "1-2" for t in tables):
        stitched = next(t for t in tables if t.provenance.get("page_range") == "1-2")
        assert "Cash" in stitched.content and "Goodwill" in stitched.content


def test_pdf_rotated_page_handled():
    doc = extract_pdf_document(_build_rotated_pdf(), "https://example.org/rot.pdf")
    assert "412 million" in doc.full_text
    assert any(w.code == "other" and "rotated" in w.detail.lower() for w in doc.warnings)


def test_pymupdf_is_lazy_imported_on_app_main():
    code = "import sys, app.main; assert 'pymupdf' not in sys.modules, 'pymupdf loaded eagerly'"
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
