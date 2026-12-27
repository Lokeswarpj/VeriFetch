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


def test_nav_table_skipped_references_demoted_and_links_preserved():
    html = """
    <html><head><title>PostgreSQL Numeric</title></head>
    <body><main>
      <div class="navheader">
        <table><tr><th>Prev</th><th>Up</th><th>Next</th></tr>
        <tr><td>8.0</td><td>Home</td><td>8.2. Monetary Types</td></tr></table>
      </div>
      <h2>8.1. Numeric Types</h2>
      <p>See the <a href="/docs/18/appendix.html">official appendix</a> for details.</p>
      <p>Table 8.2. Numeric Types</p>
      <table>
        <tr><th>Name</th><th>Storage Size</th><th>Range</th></tr>
        <tr><td>smallint</td><td>2 bytes</td><td>-32768 to +32767</td></tr>
        <tr><td>integer</td><td>4 bytes</td><td>-2147483648 to +2147483647</td></tr>
      </table>
      <h2>References</h2>
      <div class="reflist"><ol><li>Citation 1 about integer storage size precision</li></ol></div>
    </main></body></html>
    """
    doc = extract_html_document(html, "https://www.postgresql.org/docs/18/datatype-numeric.html")
    tables = [b for b in doc.blocks if b.kind == "table"]
    assert len(tables) == 1
    assert "Table 8.2" in tables[0].title
    assert "[official appendix](https://www.postgresql.org/docs/18/appendix.html)" in doc.full_text
    assert "Citation 1" not in doc.full_text


def test_medal_table_outranks_official_changes_and_references():
    html = """
    <html><head><title>2004 Summer Olympics medal table</title></head>
    <body><main>
      <h2>2004 Summer Olympics medal table</h2>
      <table class="wikitable">
        <tr><th>Rank</th><th>NOC</th><th>Gold</th><th>Silver</th><th>Bronze</th><th>Total</th></tr>
        <tr><td>5</td><td>Japan</td><td>16</td><td>9</td><td>12</td><td>37</td></tr>
        <tr><td>20</td><td>Spain</td><td>3</td><td>11</td><td>6</td><td>20</td></tr>
      </table>
      <h2>List of official changes by country</h2>
      <table class="wikitable">
        <tr><th>NOC</th><th>Gold</th><th>Silver</th><th>Bronze</th><th>Net change</th></tr>
        <tr><td>Japan</td><td>+1</td><td>-1</td><td>0</td><td>0</td></tr>
        <tr><td>Spain</td><td>0</td><td>0</td><td>+1</td><td>+1</td></tr>
      </table>
    </main></body></html>
    """
    doc = extract_html_document(html, "https://en.wikipedia.org/wiki/2004_Summer_Olympics_medal_table")
    snap = build_snapshot(
        canonical_url="https://en.wikipedia.org/wiki/2004_Summer_Olympics_medal_table",
        requested_url="https://en.wikipedia.org/wiki/2004_Summer_Olympics_medal_table",
        account_scope_hash="",
        content_hash="medals1",
        etag=None,
        last_modified=None,
        fetched_at=1000.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    ranked = rank_slices_for_query(snap.slices, "silver and bronze medals for Japan and Spain at Athens 2004")
    assert ranked
    assert "official changes" not in ranked[0].title.lower()
    assert "16" in ranked[0].content and "11" in ranked[0].content


def test_structured_json_extractors_caselaw_and_endoflife():
    import json

    from app.harness import _try_extract_structured_json

    cap_json = json.dumps({
        "name": "Anar Rafiyev v. Michael B. Mukasey",
        "name_abbreviation": "Rafiyev v. Mukasey",
        "decision_date": "2008-08-06",
        "court": {"name": "United States Court of Appeals for the Eighth Circuit"},
        "citations": [{"cite": "536 F.3d 853"}],
        "casebody": {"opinions": [{"type": "majority", "author": "Colloton", "text": "The petition for review is denied."}]},
    })
    cap_doc = _try_extract_structured_json(cap_json, "https://static.case.law/f3d/536/cases/0853-01.json")
    assert cap_doc is not None
    assert cap_doc.doc_date == "2008-08-06"
    assert "536 F.3d 853" in cap_doc.full_text
    assert "petition for review is denied" in cap_doc.full_text

    eol_json = json.dumps([
        {"cycle": "5.2", "releaseDate": "2025-04-02", "latest": "5.2.9", "latestReleaseDate": "2025-12-01", "lts": True, "eol": "2028-04-30", "support": "2025-12-01"},
        {"cycle": "4.2", "releaseDate": "2023-04-03", "latest": "4.2.27", "latestReleaseDate": "2025-12-01", "lts": True, "eol": "2026-04-30", "support": "2023-12-04"},
    ])
    eol_doc = _try_extract_structured_json(eol_json, "https://endoflife.date/api/django.json")
    assert eol_doc is not None
    assert eol_doc.blocks[0].kind == "table"
    assert "2025-04-02" in eol_doc.full_text and "2023-04-03" in eol_doc.full_text


def test_format_outline_title_and_recency_boost():
    from app.slicing import format_outline_title
    from app.storage import StoredSlice

    sec = StoredSlice(
        snapshot_id="s1",
        slice_id="vf_sec_1",
        position=0,
        kind="section",
        title="Majority Opinion (part 4)",
        heading_path="Opinion",
        content="Background facts about the case. The credibility finding was supported by substantial evidence in the record. Final order entered.",
        tokens=30,
        doc_date="2008-08-06",
        provenance={},
        warnings=[],
    )
    ft = format_outline_title(sec, "credibility finding substantial evidence")
    assert ft.startswith("Majority Opinion (part 4) —")
    assert "credibility" in ft.lower()
    assert sec.slice_id == "vf_sec_1"

    tbl = StoredSlice(
        snapshot_id="s1",
        slice_id="vf_tbl_1",
        position=1,
        kind="table",
        title="Population (Table)",
        heading_path="Population",
        content="| Province | 2016 | 2011 | Change |\n| --- | --- | --- | --- |\n| Ontario | 13,448,494 | 12,851,821 | 596,673 |\n| Saskatchewan | 1,098,352 | 1,033,381 | 64,971 |",
        tokens=55,
        doc_date=None,
        provenance={},
        warnings=[],
    )
    tt = format_outline_title(tbl, "Saskatchewan population change 2016")
    assert "Saskatchewan" in tt and "Province" in tt

    old_rel = StoredSlice(snapshot_id="s1", slice_id="old", position=0, kind="section", title="Release 1.4", heading_path="Releases", content="Go 1.4 released 2014-12-10 stable release date.", tokens=15, doc_date="2014-12-10", provenance={}, warnings=[])
    new_rel = StoredSlice(snapshot_id="s1", slice_id="new", position=10, kind="section", title="Release 1.27", heading_path="Releases", content="Go 1.27 released 2026-08-19 stable release date.", tokens=15, doc_date="2026-08-19", provenance={}, warnings=[])
    ranked = rank_slices_for_query([old_rel, new_rel], "first stable releases of the two newest Go feature series")
    assert ranked[0].slice_id == "new"


def test_wikipedia_references_cutoff_and_atomic_sec_balance_sheet():
    wiki_html = """
    <html><head><title>Example Article - Wikipedia</title></head>
    <body><main>
      <h2>History</h2><p>The river was charted in 1808.</p>
      <h2>References</h2><p>Citation spam about 1808 river measurements.</p>
      <h2>External links</h2><p>Link dump.</p>
    </main></body></html>
    """
    wdoc = extract_html_document(wiki_html, "https://en.wikipedia.org/wiki/Example_Article")
    assert "1808" in wdoc.full_text
    assert "Citation spam" not in wdoc.full_text
    assert "Link dump" not in wdoc.full_text

    rows_html = "".join(f"<tr><td>Line item {i}</td><td>{100 + i}</td><td>{90 + i}</td></tr>" for i in range(44))
    sec_html = f"""
    <html><body><table>
      <tr><th>Consolidated Balance Sheets - USD ($) $ in Millions</th><th>Dec. 31, 2023</th><th>Dec. 31, 2022</th></tr>
      {rows_html}
    </table></body></html>
    """
    sdoc = extract_html_document(sec_html, "https://www.sec.gov/Archives/edgar/data/1/0001/R5.htm")
    snap = build_snapshot(
        canonical_url="https://www.sec.gov/Archives/edgar/data/1/0001/R5.htm",
        requested_url="https://www.sec.gov/Archives/edgar/data/1/0001/R5.htm",
        account_scope_hash="",
        content_hash="sec45",
        etag=None,
        last_modified=None,
        fetched_at=1000.0,
        status_code=200,
        used_browser=False,
        doc=sdoc,
    )
    assert len(snap.slices) == 1
    assert "Consolidated Balance Sheets" in snap.slices[0].title
    assert "Overview (Table)" not in snap.slices[0].title
