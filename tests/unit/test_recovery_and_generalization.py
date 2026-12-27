"""Regression & generalization tests for Run #5/#6 recovery upgrades."""

from __future__ import annotations

import json
from pathlib import Path

from app.evidence import (
    build_hierarchy,
    build_query_focused_hierarchy,
    expand_query_aliases,
)
from app.extract.html import extract_html_document
from app.harness import _extract_csv_document, _split_legal_opinion_sections, _try_extract_structured_json
from app.search.dedupe import Candidate
from app.search.query import analyze_query
from app.search.rank import rank_candidates
from app.slicing import build_snapshot, format_outline_title, rank_slices_for_query
from app.trace import RequestTracer


def test_aher_two_pass_does_not_truncate_late_sections_and_maps_multiparts() -> None:
    sections_html = []
    for i in range(45):
        body = " ".join(f"Sentence {j} about topic alpha-{i} with filler words to expand length." for j in range(18))
        sections_html.append(f"<h2>Section {i}</h2><p>{body}</p>")
    sections_html.append("<h2>Target Appendix</h2><p>This appendix summarizes the final decision. The final verified reserve cap is 914 units for FY2025.</p>")
    html = f"<html><head><title>Long Spec</title></head><body><main>{''.join(sections_html)}</main></body></html>"

    doc = extract_html_document(html, "https://example.org/long-spec")
    snap = build_snapshot(
        canonical_url="https://example.org/long-spec",
        requested_url="https://example.org/long-spec",
        account_scope_hash="",
        content_hash="abc123",
        etag=None,
        last_modified=None,
        fetched_at=1000.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    assert len(snap.slices) > 45

    nodes = build_hierarchy(doc, snap.snapshot_id, snap.slices)
    assert any("914 units" in n.text for n in nodes), "Pass 1 must never drop late sections"

    # Query-focused AHER over top-16 slices guarantees late target slice is indexed finely
    ranked = rank_slices_for_query(snap.slices, "final verified reserve cap FY2025")
    assert "914 units" in ranked[0].content
    qf_nodes = build_query_focused_hierarchy(ranked, snap.snapshot_id, snap.canonical_url, snap.title, max_slices=16)
    assert any(n.granularity == "sentence" and "914 units" in n.text and n.slice_id == ranked[0].slice_id for n in qf_nodes)


def test_wikipedia_extraction_strips_languages_and_preserves_bridge_links() -> None:
    html = """
    <html><head><title>Example Observatory - Wikipedia</title></head>
    <body>
      <div class="vector-page-titlebar">62 languages - Français - Español - Deutsch</div>
      <div id="mw-content-text">
        <div class="mw-parser-output">
          <div class="hatnote">For other uses, see Observatory (disambiguation).</div>
          <table class="infobox">
            <tr><th>Namesake</th><td><a href="/wiki/Ada_Lovelace">Ada Lovelace</a></td></tr>
            <tr><th>Launch</th><td>1999</td></tr>
          </table>
          <p>The observatory is named after <a href="/wiki/Ada_Lovelace">Ada Lovelace</a> and <a href="/wiki/Charles_Babbage">Charles Babbage</a>. See <a href="/wiki/File:Logo.svg">logo</a>.</p>
          <h2>References</h2>
          <p>Should be cut off.</p>
        </div>
      </div>
    </body></html>
    """
    doc = extract_html_document(html, "https://en.wikipedia.org/wiki/Example_Observatory")
    full = doc.full_text
    assert "62 languages" not in full
    assert "For other uses" not in full
    assert "Should be cut off" not in full
    assert "[Ada Lovelace](https://en.wikipedia.org/wiki/Ada_Lovelace)" in full
    assert "[Charles Babbage](https://en.wikipedia.org/wiki/Charles_Babbage)" in full
    assert "File:Logo.svg" not in full


def test_table_outline_skips_numeric_rank_column_and_chunks_large_tables() -> None:
    rows = "".join(
        f"<tr><td>{i}</td><td>Country{i}</td><td>{100 - i}</td><td>{i % 10}</td><td>{i % 7}</td></tr>"
        for i in range(1, 75)
    )
    html = f"""
    <html><head><title>Games Medal Table</title></head><body><main>
      <h2>Medal Table</h2>
      <table>
        <thead><tr><th>Rank</th><th>NOC</th><th>Gold</th><th>Silver</th><th>Bronze</th></tr></thead>
        <tbody>{rows}</tbody>
      </table>
    </main></body></html>
    """
    doc = extract_html_document(html, "https://example.org/medals")
    snap = build_snapshot(
        canonical_url="https://example.org/medals",
        requested_url="https://example.org/medals",
        account_scope_hash="",
        content_hash="medals1",
        etag=None,
        last_modified=None,
        fetched_at=1000.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    # Large >50-row table must be chunked into compact <=28-row slices
    assert len(snap.slices) == 3
    ranked = rank_slices_for_query(snap.slices, "Country42 bronze medals")
    assert "Country42" in ranked[0].content
    title = format_outline_title(ranked[0], "Country42 bronze medals")
    assert "Country42" in title
    assert "| 1, 2, 3" not in title


def test_csv_document_extraction_produces_structured_table() -> None:
    raw = "queue,median_ms,memory_mb\nOxbow,12,100\nRapidline,45,640\n"
    doc = _extract_csv_document(raw, "https://example.org/data/queues.csv")
    assert len(doc.blocks) == 1
    assert doc.blocks[0].kind == "table"
    assert "| Oxbow | 12 | 100 |" in doc.blocks[0].content
    assert "| Rapidline | 45 | 640 |" in doc.blocks[0].content


def test_alias_expansion_recovers_financial_and_sports_headers() -> None:
    fin_aliases = expand_query_aliases("total current assets in FY2023")
    assert any("assets, current" in a for a in fin_aliases)

    wc_aliases = expand_query_aliases("Croatia goals scored and goals conceded")
    assert "gf" in wc_aliases
    assert "ga" in wc_aliases


def test_semantic_version_and_endoflife_ordering() -> None:
    payload = json.dumps([
        {"cycle": "1.23", "releaseDate": "2024-08-13", "latest": "1.23.12", "latestReleaseDate": "2025-08-06", "lts": False, "eol": "2025-08-12", "support": ""},
        {"cycle": "1.26", "releaseDate": "2026-02-10", "latest": "1.26.2", "latestReleaseDate": "2026-04-01", "lts": False, "eol": False, "support": ""},
        {"cycle": "1.25", "releaseDate": "2025-08-12", "latest": "1.25.8", "latestReleaseDate": "2026-03-01", "lts": True, "eol": False, "support": ""},
    ])
    doc = _try_extract_structured_json(payload, "https://endoflife.date/api/go.json")
    assert doc is not None
    lines = [ln for ln in doc.full_text.splitlines() if ln.startswith("| 1.")]
    assert lines[0].startswith("| 1.26 |")
    assert lines[1].startswith("| 1.25 |")
    assert "YES (LTS)" in lines[1]


def test_legal_opinion_section_splitting_and_majority_preference() -> None:
    text = "Intro text.\nI. Background\nFacts about arrest.\nII. Holding\nIndigent defendants have a right to counsel."
    secs = _split_legal_opinion_sections(text, "Majority Opinion")
    assert len(secs) >= 3
    assert any("Holding" in t for t, _ in secs)


def test_role_sensitive_ranking_separates_roles_and_sec_beats_wikipedia() -> None:
    cands = [
        Candidate(url="https://example.org/kitchen/sanitation-code", title="Handwashing sink & health inspection permits", snippet="Inspector sanitation compliance ordinance water tanks", raw_rank=0),
        Candidate(url="https://example.org/kitchen/cooking-line", title="Chef cooking line & burner layout", snippet="Culinary prep workstation grill fryer menu service", raw_rank=1),
        Candidate(url="https://example.org/kitchen/chassis-wiring", title="Truck chassis electrical & plumbing build", snippet="Builder generator wiring axle fabrication spec", raw_rank=2),
    ]
    r_insp = rank_candidates(cands, analyze_query("mobile kitchen", role="health inspector"), is_site_search=True)
    r_chef = rank_candidates(cands, analyze_query("mobile kitchen", role="chef"), is_site_search=True)
    r_bldr = rank_candidates(cands, analyze_query("mobile kitchen", role="builder"), is_site_search=True)
    assert "sanitation-code" in r_insp[0].url
    assert "cooking-line" in r_chef[0].url
    assert "chassis-wiring" in r_bldr[0].url

    sec_cands = [
        Candidate(url="https://en.wikipedia.org/wiki/Lam_Research", title="Lam Research", snippet="Semiconductor company FY2023 10-K assets", raw_rank=0, authority_hint=0.7),
        Candidate(url="https://www.sec.gov/Archives/edgar/data/829224/000082922423000058/R7.htm", title="STARBUCKS CORP FY2023 10-K — Consolidated Balance Sheets", snippet="Official SEC EDGAR Form 10-K balance sheet inventories current assets", raw_rank=1, authority_hint=0.99),
    ]
    r_sec = rank_candidates(sec_cands, analyze_query("Two years of inventories and total current assets in Starbucks FY2023 10-K"))
    assert "sec.gov" in r_sec[0].url


def test_request_tracer_redacts_secrets(tmp_path: Path) -> None:
    tp = tmp_path / "traces.jsonl"
    tracer = RequestTracer(tp, enabled=True)
    tracer.record(
        "/inspect",
        {
            "url": "https://example.org/page",
            "query": "test",
            "account": {"username": "alice", "password": "SUPER_SECRET_PASSWORD"},
            "cookie": "session=abc",
            "headers": {"Authorization": "Bearer secret"},
            "password": "leak",
            "latency_ms": 12.5,
        },
    )
    raw = tp.read_text(encoding="utf-8")
    assert "SUPER_SECRET_PASSWORD" not in raw
    assert "session=abc" not in raw
    assert "Bearer secret" not in raw
    data = json.loads(raw.strip())
    assert data["endpoint"] == "/inspect"
    assert data["latency_ms"] == 12.5
    assert "account" not in data
    assert "cookie" not in data
    assert "headers" not in data
    assert "password" not in data


def test_data_table_outranks_infobox_and_intro_blurb() -> None:
    html = """
    <html><head><title>1992 Summer Olympics medal table</title></head><body><main>
      <table class="infobox"><tr><th>1992 Summer Olympics</th><td>Most gold medals: Unified Team</td></tr></table>
      <h2>8.1. Overview</h2><p>Table 1 lists all medals and counts below.</p>
      <h2>Medal Table</h2>
      <table>
        <thead><tr><th>Rank</th><th>NOC</th><th>Gold</th><th>Silver</th><th>Bronze</th><th>Total</th></tr></thead>
        <tbody>
          <tr><td>1</td><td>Unified Team</td><td>45</td><td>38</td><td>29</td><td>112</td></tr>
          <tr><td>2</td><td>United States</td><td>37</td><td>34</td><td>37</td><td>108</td></tr>
          <tr><td>9</td><td>France</td><td>8</td><td>5</td><td>16</td><td>29</td></tr>
          <tr><td>10</td><td>Spain</td><td>13</td><td>7</td><td>2</td><td>22</td></tr>
          <tr><td>11</td><td>Japan</td><td>3</td><td>8</td><td>11</td><td>22</td></tr>
        </tbody>
      </table>
    </main></body></html>
    """
    doc = extract_html_document(html, "https://en.wikipedia.org/wiki/1992_Summer_Olympics_medal_table")
    snap = build_snapshot(
        canonical_url="https://en.wikipedia.org/wiki/1992_Summer_Olympics_medal_table",
        requested_url="https://en.wikipedia.org/wiki/1992_Summer_Olympics_medal_table",
        account_scope_hash="",
        content_hash="medals_ib_test",
        etag=None,
        last_modified=None,
        fetched_at=1000.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    ranked = rank_slices_for_query(snap.slices, "1992 Barcelona Summer Olympics medal table France bronze medals")
    assert ranked[0].kind == "table"
    assert "infobox" not in ranked[0].title.lower()
    assert "France" in ranked[0].content


def test_legal_majority_outranks_case_summary_stub() -> None:
    payload = json.dumps({
        "name": "Example v. State",
        "name_abbreviation": "Example v. State",
        "decision_date": "1963-03-18",
        "court": {"name": "Supreme Court"},
        "citations": [{"cite": "372 U.S. 335"}],
        "casebody": {
            "opinions": [
                {
                    "type": "majority",
                    "author": "Justice Example",
                    "text": "I. Holding\nThe Constitution guarantees appointed counsel for indigent felony defendants. " + "Context. " * 25,
                }
            ]
        },
    })
    doc = _try_extract_structured_json(payload, "https://static.case.law/us/372/cases/0335-01.json")
    assert doc is not None
    snap = build_snapshot(
        canonical_url="https://static.case.law/us/372/cases/0335-01.json",
        requested_url="https://static.case.law/us/372/cases/0335-01.json",
        account_scope_hash="",
        content_hash="legal_stub_test",
        etag=None,
        last_modified=None,
        fetched_at=1000.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    ranked = rank_slices_for_query(snap.slices, "Example v. State 372 U.S. 335 majority opinion right to counsel")
    assert "case summary" not in ranked[0].title.lower()
    assert "majority opinion" in ranked[0].title.lower()


def test_acl_venue_and_exact_year_title_outrank_generic_pages() -> None:
    acl_cands = [
        Candidate(url="https://en.wikipedia.org/wiki/African_Americans", title="African Americans", snippet="main conference recent papers front matter", raw_rank=0, authority_hint=0.7),
        Candidate(url="https://aclanthology.org/venues/acl/", title="ACL Anthology — Annual Meeting of the ACL", snippet="ACL 2026 long papers short papers", raw_rank=1, authority_hint=0.99),
    ]
    r_acl = rank_candidates(acl_cands, analyze_query("most recent ACL main conference proceedings front matter accepted papers"))
    assert "aclanthology.org/venues/acl" in r_acl[0].url

    census_cands = [
        Candidate(url="https://en.wikipedia.org/wiki/Population_of_Canada_by_province_and_territory", title="Population of Canada by province and territory", snippet="Saskatchewan population table 2016 2021", raw_rank=0, authority_hint=0.75),
        Candidate(url="https://en.wikipedia.org/wiki/2016_Canadian_census", title="2016 Canadian census", snippet="Saskatchewan population change 2016 census", raw_rank=1, authority_hint=0.70),
    ]
    r_cen = rank_candidates(census_cands, analyze_query("Saskatchewan population change 2016 Canadian census"))
    assert "2016_Canadian_census" in r_cen[0].url

