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


def test_empirical_primary_report_beats_seo_listicles_and_superseded_docs():
    cands = [
        Candidate(url="https://devtoolradar.sites.hack.produck.dev/job-queue-guide", title="The 10 best job queues, ranked", snippet="Which job queue should you use for 10,000 small jobs a day on one server?", date="2026-12-11", raw_rank=0, authority_hint=0.75),
        Candidate(url="https://cloudadvisor.sites.hack.produck.dev/job-queues-compared", title="Job queues compared by experts", snippet="Our experts compared every major job queue for 10,000 small jobs.", date="2026-12-09", raw_rank=1, authority_hint=0.75),
        Candidate(url="https://marta-builds.sites.hack.produck.dev/2026/five-queues-one-month", title="I ran five job queues for a month", snippet="One 2-core server, 10,000 jobs a day, 30 days. Raw results CSV and scripts and logs linked.", date="2026-10-19", raw_rank=2, authority_hint=0.75),
    ]
    ranked = rank_candidates(cands, analyze_query("job queue 10,000 jobs a day on one server", None), is_site_search=True)
    assert "marta-builds" in ranked[0].url
    assert ranked[0].trust > ranked[1].trust

    rfcs = [
        Candidate(url="https://www.rfc-editor.org/rfc/rfc7231.html", title="RFC 7231: HTTP/1.1 Semantics and Content", snippet="Historical/obsoleted RFC 7231. Superseded/replaced by RFC 9110.", date="2014-06-01", raw_rank=0, authority_hint=0.45),
        Candidate(url="https://www.rfc-editor.org/rfc/rfc9110.html", title="RFC 9110: HTTP Semantics", snippet="Official IETF RFC 9110: HTTP Semantics.", date="2022-06-01", raw_rank=1, authority_hint=0.96),
    ]
    rfc_ranked = rank_candidates(rfcs, analyze_query("revalidating proxy-transformed HTTP response", None))
    assert "rfc9110" in rfc_ranked[0].url


def test_broad_custom_role_ordering():
    cands = [
        Candidate(url="https://foodtruck.example/kitchen-workflow", title="Mobile Kitchen Prep & Cooking Layout", snippet="Chef workstation, grill, fryer, and burner layout for fast menu service.", raw_rank=0, authority_hint=0.8),
        Candidate(url="https://foodtruck.example/sanitation-permits", title="Health Permits, Handwashing Sinks & Sanitation Code", snippet="Inspection compliance, water sanitation, ventilation code, and food safety license.", raw_rank=1, authority_hint=0.8),
        Candidate(url="https://foodtruck.example/chassis-electrical", title="Truck Chassis, Generator Wiring & Plumbing Specs", snippet="Fabricator guide for trailer frame, axle weight, propane tank, and electrical wiring.", raw_rank=2, authority_hint=0.8),
    ]
    insp = rank_candidates(cands, analyze_query("what is a mobile kitchen", "health inspector"), is_site_search=True)
    chef = rank_candidates(cands, analyze_query("what is a mobile kitchen", "chef"), is_site_search=True)
    builder = rank_candidates(cands, analyze_query("what is a mobile kitchen", "truck builder"), is_site_search=True)
    assert insp[0].url.endswith("/sanitation-permits")
    assert chef[0].url.endswith("/kitchen-workflow")
    assert builder[0].url.endswith("/chassis-electrical")
