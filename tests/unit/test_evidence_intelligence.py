"""Unit & property-based tests for AHER, Evidence Graph, Sufficiency, Capsules, Claim Verification & Table Parsing."""

from __future__ import annotations

import random
import tempfile
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from app.contract import estimate_tokens
from app.evidence import (
    build_evidence_graph,
    build_hierarchy,
    check_sufficiency,
    classify_evidence_intent,
    expand_until_sufficient,
    retrieve_nodes,
    select_minimum_sufficient_capsule,
)
from app.extract.html import extract_html_document
from app.extract.tables import (
    build_headers,
    expand_table_grid,
    extract_financial_metadata,
    parse_numeric_cell,
    slice_table_rows,
)
from app.safety.verify import AMBIGUOUS, CONTRADICTED, INSUFFICIENT, SUPPORTED, verify_claim_against_evidence
from app.slicing import build_snapshot
from app.storage import SnapshotStore
from tests.fixtures.server import _financial_table_html, _long_page_html, _temporal_html


def test_aher_hierarchy_and_intent_classification():
    doc = extract_html_document(_financial_table_html(), "https://cobalt.example/bs")
    snap = build_snapshot(
        canonical_url="https://cobalt.example/bs",
        requested_url="https://cobalt.example/bs",
        account_scope_hash="",
        content_hash="aher1",
        etag=None,
        last_modified=None,
        fetched_at=1.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    nodes = build_hierarchy(doc, snap.snapshot_id, snap.slices)
    grans = {n.granularity for n in nodes}
    assert {"document", "table", "row", "cell", "caption"}.issubset(grans)

    i_num = classify_evidence_intent("deferred tax assets 2023")
    assert i_num.intent_type == "number"
    assert "row" in i_num.preferred_granularities

    i_claim = classify_evidence_intent("Does Rafiyev v. Mukasey back the claim?")
    assert i_claim.intent_type == "claim_verification"

    i_cmp = classify_evidence_intent("Compare 2023 and 2024 net income")
    assert i_cmp.intent_type == "comparison" and i_cmp.wants_comparison

    i_ver = classify_evidence_intent("latest stable LTS release series")
    assert i_ver.intent_type == "version_specific" and i_ver.wants_recency


def test_evidence_graph_structural_vs_inferred_and_sqlite_persistence():
    doc = extract_html_document(_temporal_html(), "https://alder.example/statute")
    snap = build_snapshot(
        canonical_url="https://alder.example/statute",
        requested_url="https://alder.example/statute",
        account_scope_hash="",
        content_hash="eg1",
        etag=None,
        last_modified=None,
        fetched_at=1.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    nodes = build_hierarchy(doc, snap.snapshot_id, snap.slices)
    graph = build_evidence_graph(nodes, doc)
    st = graph.stats()
    assert st["structural_edges"] > 0
    assert all(e.origin in {"structural", "inferred"} for e in graph.edges)
    # Inferred edges must always carry an explicit evidence_note
    for e in graph.edges:
        if e.origin == "inferred":
            assert e.evidence_note.strip() != ""

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        store = SnapshotStore(Path(tmp) / "g.db")
        store.init_schema()
        store.save_snapshot(snap)
        store.save_evidence_graph(snap.snapshot_id, nodes, graph.edges)
        loaded_n, loaded_e = store.load_evidence_graph(snap.snapshot_id)
        store.close()
        assert len(loaded_n) == len(nodes)
        assert len(loaded_e) == len(graph.edges)


def test_sufficiency_engine_expands_bare_cell_to_full_context():
    doc = extract_html_document(_financial_table_html(), "https://cobalt.example/bs")
    snap = build_snapshot(
        canonical_url="https://cobalt.example/bs",
        requested_url="https://cobalt.example/bs",
        account_scope_hash="",
        content_hash="suf1",
        etag=None,
        last_modified=None,
        fetched_at=1.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    nodes = build_hierarchy(doc, snap.snapshot_id, snap.slices)
    graph = build_evidence_graph(nodes, doc)
    intent = classify_evidence_intent("deferred tax assets 2023")
    scored = retrieve_nodes(nodes, intent, limit=15)

    cell_node = next(n for n in nodes if n.granularity == "cell" and "189.0" in n.text)
    bare_report = check_sufficiency([cell_node], intent)
    assert not bare_report.sufficient or not bare_report.checks["context_complete"]

    expanded, after_report = expand_until_sufficient([cell_node], scored, graph, intent, token_budget=1200)
    assert len(expanded) >= 2
    assert after_report.expansion_actions
    assert any(n.granularity == "row" for n in expanded)


def test_minimum_sufficient_capsule_compression_and_accuracy():
    doc = extract_html_document(_long_page_html(), "https://kestrel.example/report")
    base_tok = estimate_tokens(doc.full_text)
    snap = build_snapshot(
        canonical_url="https://kestrel.example/report",
        requested_url="https://kestrel.example/report",
        account_scope_hash="",
        content_hash="cap1",
        etag=None,
        last_modified=None,
        fetched_at=1.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )
    nodes = build_hierarchy(doc, snap.snapshot_id, snap.slices)
    graph = build_evidence_graph(nodes, doc)
    intent = classify_evidence_intent("unrestricted capital reserve 2025-09-30")
    scored = retrieve_nodes(nodes, intent, limit=20)
    cap = select_minimum_sufficient_capsule(scored, graph, intent, base_tok, token_budget=800)

    assert "$18.4 million" in cap.rendered_content
    assert cap.compression_ratio >= 0.85
    assert cap.provenance and cap.provenance[0]["url"] == "https://kestrel.example/report"


@pytest.mark.parametrize(
    ("claim", "evidence", "expected"),
    [
        # Scale equivalence vs mismatch
        ("Revenue was $3.8 billion in 2024", "Revenue was $3,800 million in 2024.", SUPPORTED),
        ("Revenue was $3.8 billion in 2024", "Revenue was $3.8 million in 2024.", CONTRADICTED),
        # Current vs total assets & net vs gross
        ("Total assets were 1,200 million in 2024", "Current assets were 1,200 million in 2024.", CONTRADICTED),
        ("Gross margin was 42.5 million in 2024", "Net margin was 42.5 million in 2024.", CONTRADICTED),
        # Percentage vs percentage points (and bps conversion)
        ("Rate increased by 5 percentage points in 2024", "Rate increased by 5% in 2024.", CONTRADICTED),
        ("Rate increased by 500 bps in 2024", "Rate increased by 5 pp in 2024.", SUPPORTED),
        # Parenthetical negative vs positive
        ("FX loss was 47.8 million in 2024", "FX loss was (47.8) million in 2024.", CONTRADICTED),
        ("FX loss was -47.8 million in 2024", "FX loss was (47.8) million in 2024.", SUPPORTED),
        # Bound qualifier trap
        ("Throughput was 25 ms in 2024", "Throughput was up to 25 ms in 2024.", AMBIGUOUS),
        # Fiscal year vs calendar year ambiguity
        ("Revenue was 500 million in FY2024", "Revenue was 500 million in 2024.", AMBIGUOUS),
        # Contextual contradiction (explicit negation after contrast clause)
        ("Company reached 920 units in 2026", "Press release says 920 units in 2026. However, audit shows it was not 920.", CONTRADICTED),
        # Contextual ambiguity (contrast clause limits applicability)
        ("Company reached 920 units in 2026", "Press release says 920 units in 2026. However, the audit noted only regional plants were included.", AMBIGUOUS),
        # Unrelated / insufficient
        ("Lunar rover mass in 2035", "Cobalt Marine reported deferred tax assets.", INSUFFICIENT),
    ],
)
def test_claim_verification_numerical_and_semantic_traps(claim: str, evidence: str, expected: str):
    res = verify_claim_against_evidence(claim, evidence)
    assert res.verdict == expected, f"{claim!r} vs {evidence!r} -> {res}"


def test_randomized_table_layouts_and_nested_tables():
    rng = random.Random(42)
    for _trial in range(15):
        n_cols = rng.randint(3, 6)
        n_rows = rng.randint(4, 10)
        span_w = rng.randint(1, n_cols - 1)
        hdr1 = f'<tr><th rowspan="2">Item</th><th colspan="{span_w}">Group A</th>'
        if 1 + span_w < n_cols:
            hdr1 += f'<th colspan="{n_cols - 1 - span_w}">Group B</th>'
        hdr1 += "</tr>"
        hdr2 = "<tr>" + "".join(f"<th>Y{2020 + c}</th>" for c in range(n_cols - 1)) + "</tr>"
        body = ""
        for r in range(n_rows):
            vals = [f"Metric {r}"] + [f"({rng.randint(10, 99)}.5)" if rng.random() < 0.3 else str(rng.randint(10, 999)) for _ in range(n_cols - 1)]
            # Randomly leave one missing cell to test ragged resilience
            if rng.random() < 0.25:
                vals[-1] = ""
            body += "<tr>" + "".join(f"<td>{v}</td>" for v in vals) + "</tr>"
        soup = BeautifulSoup(f"<table><thead>{hdr1}{hdr2}</thead><tbody>{body}</tbody></table>", "lxml")
        grid, hr = expand_table_grid(soup.find("table"))
        headers, data_rows = build_headers(grid, hr)
        assert len(headers) == n_cols
        assert all(len(row) == n_cols for row in data_rows)

    # Nested table + financial metadata + targeted row slicing
    nested_html = """
    <table>
      <tr><th>Account</th><th>2024</th><th>2023</th></tr>
      <tr><td>Cash</td><td><table><tr><td>USD</td><td>120</td></tr></table></td><td>100</td></tr>
      <tr><td>Goodwill</td><td>500</td><td>480</td></tr>
      <tr><td>Total Assets</td><td>1,200</td><td>1,100</td></tr>
    </table>
    """
    nsoup = BeautifulSoup(nested_html, "lxml")
    ngrid, nhr = expand_table_grid(nsoup.find("table"))
    nheaders, nrows = build_headers(ngrid, nhr)
    assert len(nheaders) == 3 and len(nrows) == 3
    assert "USD / 120" in nrows[0][1]
    assert parse_numeric_cell("(47.8)") == -47.8
    assert parse_numeric_cell("$ 1,234.5") == 1234.5
    meta = extract_financial_metadata(nheaders, nrows, meta="Dollars in millions")
    assert meta["units"] == "in millions" and meta["currency"] == "USD"
    sliced_md, picked = slice_table_rows(nheaders, nrows, ["goodwill"], meta="Dollars in millions", max_rows=1)
    assert "Goodwill" in sliced_md and "Total Assets" in sliced_md and 1 in picked
