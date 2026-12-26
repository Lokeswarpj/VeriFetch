"""Unit tests for query intent, role ranking, freshness, deduplication, and spam penalties."""

from __future__ import annotations

import datetime as dt

from app.search.dedupe import Candidate, deduplicate_candidates
from app.search.query import analyze_query
from app.search.rank import rank_candidates


def test_role_specific_ranking_shifts_top_result():
    cands = [
        Candidate(url="https://docs.example.org/pricing", title="Cloud Pricing & Monthly Fee", snippet="Minimum monthly charge $5, extra million requests pricing billing plan.", date="2026-10-01", raw_rank=0, authority_hint=0.9),
        Candidate(url="https://docs.example.org/limits", title="Cloud Runtime Limits & Memory", snippet="Memory 128 MB, CPU time 30s per request engineering API limits.", date="2026-10-01", raw_rank=1, authority_hint=0.9),
        Candidate(url="https://docs.example.org/security", title="Cloud Security & Sandbox Isolation", snippet="Customer isolation boundary, V8 patches, KMS encryption keys.", date="2026-10-01", raw_rank=2, authority_hint=0.9),
    ]
    fin = rank_candidates(cands, analyze_query("cloud paid plan", "finance"), is_site_search=True)
    eng = rank_candidates(cands, analyze_query("cloud paid plan", "engineering"), is_site_search=True)
    sec = rank_candidates(cands, analyze_query("cloud paid plan", "security"), is_site_search=True)
    assert fin[0].url.endswith("/pricing")
    assert eng[0].url.endswith("/limits")
    assert sec[0].url.endswith("/security")


def test_freshness_filter_and_historical_preservation():
    today = dt.date.today()
    old_date = (today - dt.timedelta(days=400)).isoformat()
    fresh_date = (today - dt.timedelta(days=10)).isoformat()
    cands = [
        Candidate(url="https://docs.example.org/v1", title="Release Notes 2024", snippet="Version 1.0 release notes", date=old_date, raw_rank=0, authority_hint=0.8),
        Candidate(url="https://docs.example.org/v2", title="Release Notes Latest 2026", snippet="Current version 2.0 release notes", date=fresh_date, raw_rank=1, authority_hint=0.8),
    ]
    # Strict max_age_days filters out old result
    filtered = rank_candidates(cands, analyze_query("latest release notes", None), max_age_days=30)
    assert len(filtered) == 1 and filtered[0].url.endswith("/v2")

    # Historical query prefers matching earlier year even though older
    hist = rank_candidates(cands, analyze_query("Release notes 2024", None))
    assert hist[0].url.endswith("/v1")


def test_original_small_site_beats_spam_and_duplicates():
    cands = [
        Candidate(url="https://top10besttools.biz/job-queues?utm_source=ads", title="Top 10 Best Job Queues Affiliate Buying Guide", snippet="Sponsored affiliate comparison of ten popular job queues for teams.", date="2026-12-01", raw_rank=0),
        Candidate(url="https://tinyeng.dev/queue-bench", title="We tested 3 job queues at 10,000 jobs/day", snippet="Benchmark measured real latency and memory across 10,000 jobs on one server.", date="2026-08-15", raw_rank=2),
        Candidate(url="https://mirror.example.net/copy", title="Top 10 Best Job Queues Affiliate Buying Guide", snippet="Sponsored affiliate comparison of ten popular job queues for teams.", date="2026-12-01", raw_rank=1),
    ]
    deduped = deduplicate_candidates(cands)
    assert len(deduped) == 2
    ranked = rank_candidates(deduped, analyze_query("job queue benchmark 10000 jobs", "engineering"))
    assert ranked[0].url == "https://tinyeng.dev/queue-bench"
    assert ranked[0].trust > ranked[1].trust


def test_no_match_empty_list_valid():
    assert rank_candidates([], analyze_query("nonexistent topic", None)) == []
