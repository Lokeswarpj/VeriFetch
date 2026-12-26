"""Unit tests for HTML, merged tables, charts, PDF extraction, slicing & token compression."""

from __future__ import annotations

from app.contract import estimate_tokens
from app.extract.html import extract_html_document
from app.extract.pdf import extract_pdf_document
from app.slicing import build_snapshot, rank_slices_for_query
from tests.fixtures.server import (
    _build_multicol_pdf,
    _build_scanned_pdf,
    _charts_html,
    _financial_table_html,
    _long_page_html,
)


def test_merged_financial_table_preserves_headers_units_negatives_and_footnotes():
    doc = extract_html_document(_financial_table_html(), "https://cobalt.example/financial")
    tables = [b for b in doc.blocks if b.kind == "table"]
    assert len(tables) == 1
    md = tables[0].content
    assert "In millions" in md
    assert "2024" in md and "2023" in md
    assert "(47.8)" in md and "(12.4)" in md
    assert "215.3" in md
    assert "tugboat division" in md


def test_charts_svg_extracted_and_image_only_warns_partial():
    doc = extract_html_document(_charts_html(), "https://solaris.example/charts")
    charts = [b for b in doc.blocks if b.kind == "chart"]
    assert len(charts) == 2
    assert "Q3 2025: 264 MWh" in charts[0].content
    assert any(w.code == "partial" for w in charts[1].warnings)


def test_long_page_deep_fact_slice_and_token_reduction():
    html = _long_page_html()
    doc = extract_html_document(html, "https://kestrel.example/report")
    snap = build_snapshot(
        canonical_url="https://kestrel.example/report",
        requested_url="https://kestrel.example/report",
        account_scope_hash="",
        content_hash="abc123",
        etag=None,
        last_modified=None,
        fetched_at=1000.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    ranked = rank_slices_for_query(snap.slices, "unrestricted capital reserve 2025-09-30")
    assert ranked
    top = ranked[0]
    assert "$18.4 million" in top.content
    assert "excluding restricted bond escrow" in top.content

    baseline_tokens = estimate_tokens(doc.full_text)
    reduction = (baseline_tokens - top.tokens) / baseline_tokens
    assert reduction >= 0.70, f"Expected >=70% reduction, got {reduction:.1%}"


def test_multicol_and_scanned_pdf_extraction():
    doc = extract_pdf_document(_build_multicol_pdf(), "https://nb.example/nx400.pdf")
    assert "42.7 mV/Pa" in doc.full_text
    assert "-20 C to +75 C" in doc.full_text
    assert doc.doc_date == "2024-05-12"

    scanned = extract_pdf_document(_build_scanned_pdf(), "https://nb.example/scan.pdf")
    assert any(w.code == "partial" for w in scanned.warnings)
