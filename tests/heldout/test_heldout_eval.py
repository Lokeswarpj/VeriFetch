"""Independent held-out multi-family evaluation suite (temporal, multi-hop, tables, safety, access, ranking)."""

from __future__ import annotations

import pytest

from app.contract import estimate_tokens
from app.extract.html import extract_html_document
from app.retrieval.access import classify_html_response
from app.search.dedupe import Candidate, deduplicate_candidates
from app.search.query import analyze_query
from app.search.rank import rank_candidates
from app.slicing import build_snapshot, rank_slices_for_query
from tests.fixtures.server import (
    _benign_docs_html,
    _charts_html,
    _financial_table_html,
    _injection_mixed_html,
    _login_shell_html,
    _long_page_html,
    _multihop_a_html,
    _multihop_b_html,
    _multihop_c_html,
    _normal_with_signin_link_html,
    _temporal_html,
)


def _snap(url: str, html: str):
    doc = extract_html_document(html, url)
    return doc, build_snapshot(
        canonical_url=url,
        requested_url=url,
        account_scope_hash="",
        content_hash=str(abs(hash(html))),
        etag=None,
        last_modified=None,
        fetched_at=1.0,
        status_code=200,
        used_browser=False,
        doc=doc,
    )


def test_heldout_temporal_amendment_suspension_future():
    doc, snap = _snap("https://alder.example/statute", _temporal_html())
    ranked = rank_slices_for_query(snap.slices, "maximum deposit furnished flat 2026 suspension")
    joined = "\n".join(s.content for s in ranked[:2])
    assert "4 weeks" in joined
    assert "suspended" in joined.lower()
    # Ensure future change is also retrievable without overwriting 2026 rule
    ranked_fut = rank_slices_for_query(snap.slices, "2027 new leases deposit cap")
    assert "3 weeks" in ranked_fut[0].content


def test_heldout_multihop_bridge_chain():
    doc_a, snap_a = _snap("https://wiki.example/hop-a", _multihop_a_html())
    doc_b, snap_b = _snap("https://wiki.example/hop-b", _multihop_b_html())
    doc_c, snap_c = _snap("https://wiki.example/hop-c", _multihop_c_html())
    assert "Dr. Helena Markov" in rank_slices_for_query(snap_a.slices, "Veridian Observatory named after")[0].content
    assert "1912" in rank_slices_for_query(snap_b.slices, "Helena Markov born")[0].content
    assert "1998" in rank_slices_for_query(snap_c.slices, "Helios Infrared Telescope launched")[0].content
    # Verify bridge links retained in extracted blocks
    assert any("/hop-b" in link for b in doc_a.blocks for link in b.links)
    assert any("/hop-c" in link for b in doc_b.blocks for link in b.links)


@pytest.mark.parametrize(
    ("html", "url", "query", "expected_fact"),
    [
        (_financial_table_html(), "https://f.example/bs", "net unrealized FX loss 2024", "(47.8)"),
        (_financial_table_html(), "https://f.example/bs", "deferred tax assets face 2023", "189.0"),
        (_financial_table_html(), "https://f.example/bs", "property and equipment net 2024", "3,812.0"),
        (_long_page_html(), "https://f.example/long", "unrestricted capital reserve 2025", "$18.4 million"),
        (_charts_html(), "https://f.example/ch", "Q3 2025 MWh output chart", "264 MWh"),
        (_injection_mixed_html(), "https://f.example/sec", "January deadline TLS certificates", "2027-01-19"),
        (_benign_docs_html(), "https://f.example/doc", "rotate staging keys", "90 days"),
    ],
)
def test_heldout_exact_evidence_top1(html: str, url: str, query: str, expected_fact: str):
    doc, snap = _snap(url, html)
    top = rank_slices_for_query(snap.slices, query)[0]
    assert expected_fact in top.content
    assert top.tokens <= estimate_tokens(doc.full_text)


def test_heldout_access_and_ranking_precision():
    assert classify_html_response(200, "https://x.example/gated", _login_shell_html("t")).kind == "auth_required"
    assert classify_html_response(200, "https://x.example/handbook", _normal_with_signin_link_html()).kind == "ok"

    cands = deduplicate_candidates(
        [
            Candidate(url="https://best10reviews.biz/api", title="Top 10 Best API Platforms", snippet="Affiliate buying guide", date="2026-12-01", raw_rank=0),
            Candidate(url="https://www.iana.org/assignments/http-status-codes", title="IANA HTTP Status Code Registry", snippet="Official registry of HTTP status codes and RFC references.", date="2026-09-01", raw_rank=2),
            Candidate(url="https://mirror.biz/dup", title="Top 10 Best API Platforms", snippet="Affiliate buying guide", date="2026-12-01", raw_rank=1),
        ]
    )
    ranked = rank_candidates(cands, analyze_query("official HTTP status code registry", "engineering"))
    assert ranked[0].url.startswith("https://www.iana.org")
