"""Finite-state async orchestration harness with deadline propagation & graceful fallback."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import re
import time

from app.config import Settings
from app.contract import (
    FindRequest,
    FindResponse,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
    OutlineSlice,
    WarningItem,
    make_warning,
)
from app.evidence import (
    build_evidence_graph,
    build_hierarchy,
    build_query_focused_hierarchy,
    classify_evidence_intent,
    expand_query_aliases,
    retrieve_nodes,
    select_minimum_sufficient_capsule,
)
from app.extract.html import extract_html_document
from app.extract.normalize import normalize_whitespace, parse_iso_date
from app.extract.pdf import extract_pdf_document
from app.extract.structure import ExtractedBlock, ExtractedDocument
from app.extract.tables import format_table_markdown
from app.metrics import MetricsCollector
from app.retrieval.access import AccountSessionManager, classify_html_response
from app.retrieval.browser import BrowserRenderer
from app.retrieval.fetch import AdaptiveFetcher, FetchError
from app.retrieval.url_policy import UnsafeURLError, canonicalize_url, extract_origin, validate_url
from app.safety.injection import scan_plain_text
from app.safety.verify import verify_claim_against_evidence
from app.search.dedupe import deduplicate_candidates
from app.search.providers import SearchRegistry, search_source_url
from app.search.query import analyze_query
from app.search.rank import rank_candidates
from app.slicing import build_snapshot, format_outline_title, rank_slices_for_query
from app.storage import SnapshotStore, StoredSnapshot
from app.trace import RequestTracer


class EngineError(RuntimeError):
    def __init__(self, code: str, message: str, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code  # unsupported | blocked | not_found | internal
        self.http_status = http_status


class VeriFetchHarness:
    """Orchestrates /find, /inspect, and /open safely within strict per-request deadlines."""

    def __init__(
        self,
        settings: Settings,
        store: SnapshotStore,
        fetcher: AdaptiveFetcher,
        browser: BrowserRenderer | None,
        sessions: AccountSessionManager,
        search_registry: SearchRegistry,
        metrics: MetricsCollector,
        tracer: RequestTracer | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.fetcher = fetcher
        self.browser = browser
        self.sessions = sessions
        self.search_registry = search_registry
        self.metrics = metrics
        self.tracer = tracer
        self._concurrency_sem = asyncio.Semaphore(settings.max_concurrency)

    def _deadline(self) -> float:
        return time.monotonic() + (self.settings.request_deadline_ms / 1000.0)

    def _scope_hash(self, url: str, account) -> str:
        if account is None:
            return ""
        return account.scope_hash(extract_origin(url))

    async def handle_find(self, req: FindRequest) -> FindResponse:
        started = time.perf_counter()
        deadline = self._deadline()
        async with self._concurrency_sem:
            intent = analyze_query(req.query, req.role)
            max_age = req.freshness.max_age_days if req.freshness is not None else None

            is_site_search = req.source is not None
            try:
                rem = max(1.5, deadline - time.monotonic() - 1.0)
                if req.source is not None:
                    raw_cands = await asyncio.wait_for(
                        search_source_url(
                            req.source.search_url,
                            req.query,
                            self.fetcher,
                            self.browser,
                            self.sessions,
                            self.settings,
                            account=req.account,
                            deadline_at=deadline,
                        ),
                        timeout=rem,
                    )
                else:
                    # Never forward account credentials to general search providers!
                    raw_cands = await asyncio.wait_for(
                        self.search_registry.discover_general(
                            self.fetcher.client,
                            req.query,
                            role=req.role,
                            deadline_at=deadline,
                        ),
                        timeout=rem,
                    )
            except TimeoutError as exc:
                ms = (time.perf_counter() - started) * 1000
                self.metrics.record_request("/find", ms, error_code="internal")
                if self.tracer:
                    self.tracer.record("/find", {"query": req.query, "role": req.role, "site_search": is_site_search, "latency_ms": round(ms, 1), "error": "timeout"})
                raise EngineError("internal", "Discovery timed out before deadline.", 504) from exc
            except UnsafeURLError as exc:
                ms = (time.perf_counter() - started) * 1000
                self.metrics.record_request("/find", ms, error_code="blocked")
                if self.tracer:
                    self.tracer.record("/find", {"query": req.query, "role": req.role, "site_search": is_site_search, "latency_ms": round(ms, 1), "error": "blocked"})
                raise EngineError("blocked", str(exc), 403) from exc
            except FetchError as exc:
                code = "blocked" if exc.code == "blocked" else "internal"
                status = 403 if code == "blocked" else 504 if exc.code == "timeout" else 502
                ms = (time.perf_counter() - started) * 1000
                self.metrics.record_request("/find", ms, error_code=code)
                if self.tracer:
                    self.tracer.record("/find", {"query": req.query, "role": req.role, "site_search": is_site_search, "latency_ms": round(ms, 1), "error": code})
                raise EngineError(code, str(exc), status) from exc

            deduped = deduplicate_candidates(raw_cands)
            results = rank_candidates(
                deduped,
                intent,
                max_age_days=max_age,
                max_results=10,
                is_site_search=is_site_search,
            )
            ms = (time.perf_counter() - started) * 1000
            self.metrics.record_request("/find", ms)
            if self.tracer:
                self.tracer.record(
                    "/find",
                    {
                        "query": req.query,
                        "role": req.role,
                        "site_search": is_site_search,
                        "latency_ms": round(ms, 1),
                        "result_count": len(results),
                        "top_results": [{"url": r.url, "title": r.title[:100], "trust": r.trust, "date": r.date} for r in results[:6]],
                    },
                )
            return FindResponse(results=results)

    async def handle_inspect(self, req: InspectRequest) -> InspectResponse:
        started = time.perf_counter()
        deadline = self._deadline()

        try:
            validated_url = validate_url(req.url, self.settings)
        except UnsafeURLError as exc:
            self.metrics.record_request("/inspect", (time.perf_counter() - started) * 1000, error_code="blocked")
            raise EngineError("blocked", str(exc), 403) from exc

        canon = canonicalize_url(validated_url)
        scope = self._scope_hash(validated_url, req.account)

        async with self._concurrency_sem:
            # 1. Check fresh cached snapshot / conditional revalidation metadata
            latest_meta = self.store.get_latest_meta(canon, scope)
            cache_hit = False
            snap: StoredSnapshot | None = None
            now = time.time()

            if latest_meta and (now - latest_meta["fetched_at"]) <= self.settings.cache_ttl_seconds:
                snap = self.store.get_snapshot(latest_meta["snapshot_id"])
                if snap is not None:
                    cache_hit = True

            used_browser = False
            if snap is None:
                try:
                    res = await self.fetcher.fetch(
                        validated_url,
                        account=req.account,
                        deadline_at=deadline,
                        etag=latest_meta["etag"] if latest_meta else None,
                        last_modified=latest_meta["last_modified"] if latest_meta else None,
                    )
                except UnsafeURLError as exc:
                    self.metrics.record_request("/inspect", (time.perf_counter() - started) * 1000, error_code="blocked")
                    raise EngineError("blocked", str(exc), 403) from exc
                except FetchError as exc:
                    if exc.code == "blocked":
                        self.metrics.record_request("/inspect", (time.perf_counter() - started) * 1000, error_code="blocked")
                        raise EngineError("blocked", str(exc), 403) from exc
                    if exc.code == "timeout":
                        self.metrics.record_request("/inspect", (time.perf_counter() - started) * 1000, error_code="internal")
                        raise EngineError("internal", str(exc), 504) from exc
                    self.metrics.record_request("/inspect", (time.perf_counter() - started) * 1000, error_code="internal")
                    raise EngineError("internal", str(exc), 502) from exc

                # Conditional GET 304 Not Modified — reuse existing immutable snapshot
                if res.not_modified and latest_meta:
                    self.store.touch_latest(canon, scope, res.etag, res.last_modified)
                    snap = self.store.get_snapshot(latest_meta["snapshot_id"])
                    cache_hit = snap is not None

                if snap is None:
                    snap, used_browser = await self._process_fetched_response(
                        req=req,
                        canon=canon,
                        scope=scope,
                        res=res,
                        deadline=deadline,
                    )

            aliases = expand_query_aliases(req.query)
            ranked = rank_slices_for_query(snap.slices, req.query, limit=40, alias_terms=aliases)

            # Query-focused non-truncating AHER + Evidence Graph + Sufficiency + MSEC Capsule
            capsule_primary_sid: str | None = None
            capsule_sufficient = False
            capsule_missing: list[str] = []
            if ranked:
                def _run_evidence_pipeline():
                    qf_nodes = build_query_focused_hierarchy(
                        ranked,
                        snap.snapshot_id,
                        snap.canonical_url,
                        snap.title,
                        max_slices=16,
                    )
                    graph = build_evidence_graph(qf_nodes, None, run_claim_pairs=False)
                    intent = classify_evidence_intent(req.query)
                    scored_nodes = retrieve_nodes(qf_nodes, intent, limit=24)
                    capsule = select_minimum_sufficient_capsule(
                        scored_nodes,
                        graph,
                        intent,
                        baseline_tokens=max(snap.full_tokens, 1),
                        token_budget=1400,
                        deadline_at=deadline,
                    )
                    return intent, capsule

                intent, capsule = await asyncio.to_thread(_run_evidence_pipeline)
                capsule_sufficient = capsule.sufficiency.sufficient
                capsule_missing = list(capsule.sufficiency.missing)
                capsule_primary_sid = capsule.primary_slice_id

                # Guarded promotion: ONLY promote capsule.primary_slice_id to #1 when:
                # 1) capsule is sufficient, 2) not a recency-ordered release table,
                # 3) slice is substantive (table or >= 40 tokens), and
                # 4) slice matches at least one query token or alias token.
                q_chk = set(intent.tokens) | {t for a in aliases for t in re.findall(r"[a-z0-9]{2,}", a.lower())}
                if capsule_sufficient and capsule_primary_sid and not intent.wants_recency:
                    for i, sl in enumerate(ranked):
                        if sl.slice_id == capsule_primary_sid:
                            sl_hay = f"{sl.title} {sl.content}".lower()
                            is_substantive = sl.kind == "table" or sl.tokens >= 40
                            has_overlap = not q_chk or any(t in sl_hay for t in q_chk)
                            if i > 0 and is_substantive and has_overlap:
                                ranked = [sl, *ranked[:i], *ranked[i + 1 :]]
                            break

                # Bounded Pass-2 adaptive recovery: surface complementary graph/neighbor slices in slots #2-#3
                if not capsule_sufficient and ranked:
                    pos_map = {sl.position: sl for sl in snap.slices}
                    ranked_ids = {sl.slice_id for sl in ranked}
                    extras: list = []
                    # Check persisted graph SUPERSEDES/CONTRADICTS neighbors + adjacent multi-part slices
                    top_pos = ranked[0].position
                    for adj_pos in (top_pos - 1, top_pos + 1):
                        adj = pos_map.get(adj_pos)
                        if adj and adj.slice_id not in ranked_ids and adj.heading_path == ranked[0].heading_path:
                            extras.append(adj)
                            ranked_ids.add(adj.slice_id)
                    for nb_node in capsule.selected_nodes[1:3]:
                        if nb_node.slice_id and nb_node.slice_id not in ranked_ids:
                            for s_cand in snap.slices:
                                if s_cand.slice_id == nb_node.slice_id:
                                    extras.append(s_cand)
                                    ranked_ids.add(s_cand.slice_id)
                                    break
                    if extras:
                        ranked = [ranked[0], *extras[:2], *ranked[1:]][:40]

            outline = [
                OutlineSlice(
                    slice_id=sl.slice_id,
                    kind=sl.kind,
                    title=format_outline_title(sl, req.query),
                    tokens=sl.tokens,
                )
                for sl in ranked
            ]
            warnings = list(snap.warnings)
            ms = (time.perf_counter() - started) * 1000
            self.metrics.record_request(
                "/inspect",
                ms,
                warning_codes=[w.code for w in warnings],
                cache_hit=cache_hit,
                used_browser=used_browser,
                baseline_tokens=snap.full_tokens,
                returned_tokens=min((s.tokens for s in ranked[:1]), default=0),
            )
            if self.tracer:
                self.tracer.record(
                    "/inspect",
                    {
                        "url": req.url,
                        "query": req.query,
                        "latency_ms": round(ms, 1),
                        "cache_hit": cache_hit,
                        "used_browser": used_browser,
                        "full_tokens": snap.full_tokens,
                        "total_slices": len(snap.slices),
                        "outline_count": len(outline),
                        "warnings": [w.code for w in warnings],
                        "capsule_sufficient": capsule_sufficient,
                        "capsule_missing": capsule_missing,
                        "capsule_primary_slice_id": capsule_primary_sid,
                        "top_slices": [{"slice_id": o.slice_id, "kind": o.kind, "tokens": o.tokens, "title": o.title[:100]} for o in outline[:6]],
                    },
                )
            return InspectResponse(outline=outline, warnings=warnings)

    async def _process_fetched_response(
        self,
        *,
        req: InspectRequest,
        canon: str,
        scope: str,
        res,
        deadline: float,
    ) -> tuple[StoredSnapshot, bool]:
        extra_warnings: list[WarningItem] = []
        if res.truncated:
            extra_warnings.append(make_warning("partial", "Source response exceeded fetch cap or deadline and was truncated."))

        used_browser = False
        if res.is_pdf:
            try:
                doc = await asyncio.to_thread(
                    extract_pdf_document,
                    res.content,
                    res.final_url,
                    max_pages=self.settings.max_pdf_pages,
                )
            except Exception as exc:
                raise EngineError("unsupported", f"Could not extract PDF: {exc}", 415) from exc
            snap = build_snapshot(
                canonical_url=canon,
                requested_url=req.url,
                account_scope_hash=scope,
                content_hash=res.content_hash,
                etag=res.etag,
                last_modified=res.last_modified,
                fetched_at=time.time(),
                status_code=res.status_code,
                used_browser=False,
                doc=doc,
                extra_warnings=extra_warnings,
            )
            saved = self.store.save_snapshot(snap)
            self._persist_graph(saved.snapshot_id, doc, saved.slices)
            return saved, False

        ct_l = (res.content_type or "").lower()
        is_csv = "text/csv" in ct_l or "application/csv" in ct_l or res.final_url.lower().split("?", 1)[0].endswith(".csv")
        if is_csv:
            raw_txt = res.text or ""
            cleaned, findings = scan_plain_text(raw_txt)
            if findings:
                extra_warnings.append(make_warning("injection", f"Quarantined {len(findings)} suspicious instruction line(s)."))
            doc = _extract_csv_document(cleaned, res.final_url)
            snap = build_snapshot(
                canonical_url=canon,
                requested_url=req.url,
                account_scope_hash=scope,
                content_hash=res.content_hash,
                etag=res.etag,
                last_modified=res.last_modified,
                fetched_at=time.time(),
                status_code=res.status_code,
                used_browser=False,
                doc=doc,
                extra_warnings=extra_warnings,
            )
            saved = self.store.save_snapshot(snap)
            self._persist_graph(saved.snapshot_id, doc, saved.slices)
            return saved, False

        if "text/plain" in ct_l or "text/markdown" in ct_l or "application/json" in ct_l:
            raw_txt = res.text or ""
            structured_doc = _try_extract_structured_json(raw_txt, res.final_url) if "application/json" in ct_l else None
            if structured_doc is not None:
                doc = structured_doc
            else:
                cleaned, findings = scan_plain_text(raw_txt)
                if findings:
                    extra_warnings.append(make_warning("injection", f"Quarantined {len(findings)} suspicious instruction line(s)."))
                norm = normalize_whitespace(cleaned)
                doc = ExtractedDocument(
                    url=res.final_url,
                    title=res.final_url.rsplit("/", 1)[-1] or res.final_url,
                    doc_date=None,
                    blocks=[
                        ExtractedBlock(
                            kind="section",
                            title=res.final_url.rsplit("/", 1)[-1] or "Document",
                            heading_path="Document",
                            content=norm,
                            provenance={"url": res.final_url, "heading_path": "Document", "kind": "section"},
                        )
                    ] if norm else [],
                    full_text=norm,
                )
            snap = build_snapshot(
                canonical_url=canon,
                requested_url=req.url,
                account_scope_hash=scope,
                content_hash=res.content_hash,
                etag=res.etag,
                last_modified=res.last_modified,
                fetched_at=time.time(),
                status_code=res.status_code,
                used_browser=False,
                doc=doc,
                extra_warnings=extra_warnings,
            )
            saved = self.store.save_snapshot(snap)
            self._persist_graph(saved.snapshot_id, doc, saved.slices)
            return saved, False

        html = res.text or ""
        access = classify_html_response(res.status_code, res.final_url, html, res.content_type)

        # Handle auth shell: try authorized form login ONCE if account credentials supplied
        if access.kind == "auth_required":
            if req.account is not None and req.account.login_url and req.account.username and req.account.password:
                logged_in = await self.sessions.try_form_login(self.fetcher.client, res.final_url, req.account, self.settings)
                if logged_in and (deadline - time.monotonic()) > 1.5:
                    res = await self.fetcher.fetch(req.url, account=req.account, deadline_at=deadline)
                    html = res.text or ""
                    access = classify_html_response(res.status_code, res.final_url, html, res.content_type)

            if access.kind == "auth_required":
                extra_warnings.append(make_warning("login_required", access.reason))
                empty_doc = ExtractedDocument(url=res.final_url, title="Authentication required", doc_date=None, blocks=[], full_text="")
                snap = build_snapshot(
                    canonical_url=canon,
                    requested_url=req.url,
                    account_scope_hash=scope,
                    content_hash=res.content_hash or hashlib.sha256(b"login_required").hexdigest(),
                    etag=None,
                    last_modified=None,
                    fetched_at=time.time(),
                    status_code=res.status_code,
                    used_browser=False,
                    doc=empty_doc,
                    extra_warnings=extra_warnings,
                )
                return self.store.save_snapshot(snap), False

        if access.kind == "forbidden" or access.kind == "challenge":
            raise EngineError("blocked", access.reason, 403)

        if access.kind == "soft_404":
            extra_warnings.append(make_warning("not_found", access.reason))
            empty_doc = ExtractedDocument(url=res.final_url, title="Not found", doc_date=None, blocks=[], full_text="")
            snap = build_snapshot(
                canonical_url=canon,
                requested_url=req.url,
                account_scope_hash=scope,
                content_hash=res.content_hash,
                etag=res.etag,
                last_modified=res.last_modified,
                fetched_at=time.time(),
                status_code=res.status_code,
                used_browser=False,
                doc=empty_doc,
                extra_warnings=extra_warnings,
            )
            return self.store.save_snapshot(snap), False

        if access.kind == "unsupported_media":
            raise EngineError("unsupported", access.reason, 415)

        if access.kind == "js_shell" and self.browser is not None and self.settings.browser_enabled:
            rem_ms = int((deadline - time.monotonic()) * 1000) - 500
            if rem_ms >= 2000:
                try:
                    origin = extract_origin(res.final_url)
                    cookies = self.sessions.get_cookies(origin, req.account, self.settings, res.final_url) if req.account else None
                    final_u, rendered_html, rendered_status = await self.browser.render(
                        res.final_url,
                        timeout_ms=min(self.settings.browser_timeout_ms, rem_ms),
                        cookies=cookies,
                    )
                    html = rendered_html
                    res.final_url = final_u
                    res.status_code = rendered_status
                    res.content_hash = hashlib.sha256(html.encode("utf-8", errors="replace")).hexdigest()
                    used_browser = True
                    # Reclassify after JS hydration (e.g. SPA login shell!)
                    re_access = classify_html_response(res.status_code, res.final_url, html, "text/html")
                    if re_access.kind == "auth_required":
                        extra_warnings.append(make_warning("login_required", re_access.reason))
                        empty_doc = ExtractedDocument(url=res.final_url, title="Authentication required", doc_date=None, blocks=[], full_text="")
                        snap = build_snapshot(
                            canonical_url=canon,
                            requested_url=req.url,
                            account_scope_hash=scope,
                            content_hash=res.content_hash,
                            etag=None,
                            last_modified=None,
                            fetched_at=time.time(),
                            status_code=res.status_code,
                            used_browser=True,
                            doc=empty_doc,
                            extra_warnings=extra_warnings,
                        )
                        return self.store.save_snapshot(snap), True
                except Exception as exc:
                    extra_warnings.append(make_warning("partial", f"JS rendering failed; returning raw shell ({type(exc).__name__})."))

        doc = await asyncio.to_thread(extract_html_document, html, res.final_url)
        snap = build_snapshot(
            canonical_url=canon,
            requested_url=req.url,
            account_scope_hash=scope,
            content_hash=res.content_hash,
            etag=res.etag,
            last_modified=res.last_modified,
            fetched_at=time.time(),
            status_code=res.status_code,
            used_browser=used_browser,
            doc=doc,
            extra_warnings=extra_warnings,
        )
        saved = self.store.save_snapshot(snap)
        await asyncio.to_thread(self._persist_graph, saved.snapshot_id, doc, saved.slices)
        return saved, used_browser

    def _persist_graph(self, snapshot_id: str, doc: ExtractedDocument, slices) -> None:
        """Build & persist AHER hierarchy and provenance-aware Evidence Graph without failing retrieval."""
        if not doc.blocks or not slices:
            return
        try:
            nodes = build_hierarchy(doc, snapshot_id, slices)
            graph = build_evidence_graph(nodes, doc)
            self.store.save_evidence_graph(snapshot_id, nodes, graph.edges)
        except Exception:
            pass

    async def analyze_for_showcase(
        self,
        *,
        query: str,
        url: str = "",
        raw_html: str = "",
        claim: str | None = None,
        role: str | None = None,
    ) -> dict:
        """Run the full real Evidence Intelligence pipeline and return structured telemetry for /showcase."""
        t0 = time.perf_counter()
        source_url = url.strip() or "https://showcase.local/document"
        if raw_html.strip():
            html = raw_html
            fetch_ms = 0.0
        elif url.strip():
            tf = time.perf_counter()
            validated = validate_url(url.strip(), self.settings)
            res = await self.fetcher.fetch(validated, deadline_at=self._deadline())
            fetch_ms = round((time.perf_counter() - tf) * 1000, 2)
            html = res.text or ""
            source_url = res.final_url
        else:
            raise EngineError("unsupported", "Provide either 'url' or 'raw_html'.", 400)

        te = time.perf_counter()
        doc = await asyncio.to_thread(extract_html_document, html, source_url)
        chash = hashlib.sha256(html.encode("utf-8", errors="replace")).hexdigest()
        snap = build_snapshot(
            canonical_url=source_url,
            requested_url=source_url,
            account_scope_hash="",
            content_hash=chash,
            etag=None,
            last_modified=None,
            fetched_at=time.time(),
            status_code=200,
            used_browser=False,
            doc=doc,
        )
        nodes = build_hierarchy(doc, snap.snapshot_id, snap.slices)
        graph = build_evidence_graph(nodes, doc)
        extract_ms = round((time.perf_counter() - te) * 1000, 2)

        tr = time.perf_counter()
        intent = classify_evidence_intent(query, role=role)
        scored_nodes = retrieve_nodes(nodes, intent, limit=20)
        capsule = select_minimum_sufficient_capsule(
            scored_nodes,
            graph,
            intent,
            baseline_tokens=max(snap.full_tokens, 1),
            token_budget=1400,
        )
        retrieve_ms = round((time.perf_counter() - tr) * 1000, 2)

        verification = None
        if claim and claim.strip():
            vr = verify_claim_against_evidence(claim.strip(), capsule.rendered_content or doc.full_text)
            verification = {
                "claim": claim.strip(),
                "verdict": vr.verdict_upper,
                "entity_overlap": vr.entity_overlap,
                "number_match": vr.number_match,
                "unit_match": vr.unit_match,
                "date_match": vr.date_match,
                "qualifier_match": vr.qualifier_match,
                "negation_mismatch": vr.negation_mismatch,
                "scale_mismatch": vr.scale_mismatch,
                "bound_mismatch": vr.bound_mismatch,
                "matched_span": vr.matched_span,
                "contradicting_span": vr.contradicting_span,
                "reason": vr.reason,
            }

        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        tables_summary = [
            {
                "title": b.title,
                "headers": b.table_header or [],
                "rows_preview": (b.table_rows or [])[:8],
                "units": b.units,
                "currency": b.currency,
                "periods": b.periods,
                "is_restated": b.is_restated,
                "footnotes": b.footnotes,
            }
            for b in doc.blocks
            if b.kind == "table"
        ]

        return {
            "source_url": source_url,
            "document_title": doc.title,
            "doc_date": doc.doc_date,
            "warnings": [w.model_dump() for w in doc.warnings],
            "intent": {
                "type": intent.intent_type,
                "entities": intent.entities,
                "numbers": intent.numbers,
                "years": intent.years,
                "periods": intent.periods,
                "units": intent.units,
                "preferred_granularities": list(intent.preferred_granularities),
            },
            "metrics": {
                "baseline_tokens": snap.full_tokens,
                "capsule_tokens": capsule.tokens,
                "compression_pct": round(capsule.compression_ratio * 100.0, 2),
                "fetch_ms": fetch_ms,
                "extract_and_graph_ms": extract_ms,
                "retrieve_and_capsule_ms": retrieve_ms,
                "total_ms": total_ms,
                "slice_count": len(snap.slices),
            },
            "graph": graph.to_dict(max_nodes=80, max_edges=120),
            "capsule": capsule.to_dict(),
            "verification": verification,
            "tables": tables_summary[:5],
            "original_preview": doc.full_text[:3000],
        }

    async def handle_open(self, req: OpenRequest) -> OpenResponse:
        started = time.perf_counter()
        try:
            validated_url = validate_url(req.url, self.settings)
        except UnsafeURLError as exc:
            self.metrics.record_request("/open", (time.perf_counter() - started) * 1000, error_code="blocked")
            raise EngineError("blocked", str(exc), 403) from exc

        canon = canonicalize_url(validated_url)
        scope = self._scope_hash(validated_url, req.account)
        sl = self.store.get_slice(canon, req.url, req.slice_id, scope)
        if sl is None:
            ms = (time.perf_counter() - started) * 1000
            self.metrics.record_request("/open", ms, error_code="not_found")
            if self.tracer:
                self.tracer.record("/open", {"url": req.url, "slice_id": req.slice_id, "latency_ms": round(ms, 1), "error": "not_found"})
            raise EngineError("not_found", f"No such slice '{req.slice_id}' for the requested URL and account scope.", 404)

        ms = (time.perf_counter() - started) * 1000
        self.metrics.record_request(
            "/open",
            ms,
            warning_codes=[w.code for w in sl.warnings],
            returned_tokens=sl.tokens,
        )
        if self.tracer:
            self.tracer.record(
                "/open",
                {
                    "url": req.url,
                    "slice_id": req.slice_id,
                    "kind": sl.kind,
                    "tokens": sl.tokens,
                    "date": sl.doc_date,
                    "warnings": [w.code for w in sl.warnings],
                    "latency_ms": round(ms, 1),
                },
            )
        return OpenResponse(
            slice_id=req.slice_id,
            kind=sl.kind,
            content=sl.content,
            date=sl.doc_date,
            warnings=list(sl.warnings),
        )


def _extract_csv_document(raw_text: str, url: str) -> ExtractedDocument:
    """Parse CSV into a clean structured Markdown table ExtractedDocument."""
    rows_all = [r for r in csv.reader(io.StringIO(raw_text.lstrip("\ufeff"))) if any(c.strip() for c in r)]
    title = url.rstrip("/").rsplit("/", 1)[-1] or "CSV Table"
    if not rows_all:
        return ExtractedDocument(url=url, title=title, doc_date=None, blocks=[], full_text="")
    headers = [c.strip() or f"Col {i + 1}" for i, c in enumerate(rows_all[0])]
    data_rows = [[c.strip() for c in r] + [""] * max(0, len(headers) - len(r)) for r in rows_all[1:]]
    if not data_rows:
        data_rows = [headers]
        headers = [f"Col {i + 1}" for i in range(len(data_rows[0]))]
    md = format_table_markdown(headers, data_rows, meta=f"CSV data from {title}")
    block = ExtractedBlock(
        kind="table",
        title=f"{title} (CSV Table)",
        heading_path=title,
        content=md,
        table_header=headers,
        table_rows=data_rows,
        table_meta=f"CSV data from {title}",
        provenance={"url": url, "heading_path": title, "kind": "table"},
    )
    return ExtractedDocument(url=url, title=title, doc_date=None, blocks=[block], full_text=md)


_LEGAL_SECTION_SPLIT_RE = re.compile(
    r"(?m)(?=^\s*(?:(?:I|II|III|IV|V|VI|VII|VIII|IX|X|XI|XII)\.\s+|(?:SYLLABUS|HELD|HOLDING|BACKGROUND|DISCUSSION|CONCLUSION):?\s*$|\*[A-Z][A-Za-z ]{2,25}\*))"
)


def _split_legal_opinion_sections(text: str, base_title: str) -> list[tuple[str, str]]:
    """Split long court opinions on Roman-numeral / legal heading boundaries."""
    parts = [p.strip() for p in _LEGAL_SECTION_SPLIT_RE.split(text) if p.strip()]
    if len(parts) <= 1:
        return [(base_title, text)]
    sections: list[tuple[str, str]] = []
    for idx, part in enumerate(parts):
        first_line = part.splitlines()[0].strip()[:60]
        if re.match(r"^(?:I|II|III|IV|V|VI|VII|VIII|IX|X|XI|XII)\.\s*$", first_line) or re.match(
            r"^(?:SYLLABUS|HELD|HOLDING|BACKGROUND|DISCUSSION|CONCLUSION):?$", first_line, re.I
        ):
            sec_title = f"{base_title} — {first_line.rstrip(':')}"
        elif re.match(r"^(?:I|II|III|IV|V|VI|VII|VIII|IX|X|XI|XII)\.\s+", first_line):
            sec_title = f"{base_title} — {first_line[:45]}"
        else:
            sec_title = f"{base_title} — Section {idx + 1}" if idx > 0 else base_title
        sections.append((sec_title, part))
    return sections


def _try_extract_structured_json(raw_text: str, url: str) -> ExtractedDocument | None:
    """Convert known official JSON API shapes (Harvard Caselaw, endoflife.date) into clean slices."""
    try:
        data = json.loads(raw_text)
    except Exception:
        return None

    # 1. Harvard Caselaw Access Project opinion JSON
    if isinstance(data, dict) and isinstance(data.get("casebody"), dict) and isinstance(data["casebody"].get("opinions"), list):
        case_name = str(data.get("name_abbreviation") or data.get("name") or url).strip()
        full_name = str(data.get("name") or case_name).strip()
        dec_date = parse_iso_date(str(data.get("decision_date") or ""))
        court = (data.get("court") or {}).get("name", "") if isinstance(data.get("court"), dict) else ""
        cites = ", ".join(str(c.get("cite", "")) for c in (data.get("citations") or []) if isinstance(c, dict) and c.get("cite"))
        meta_lines = [
            f"Case: {full_name}",
            f"Citations: {cites}" if cites else "",
            f"Court: {court}" if court else "",
            f"Decision date: {dec_date}" if dec_date else "",
        ]
        blocks: list[ExtractedBlock] = [
            ExtractedBlock(
                kind="section",
                title=f"{case_name} — Case Summary",
                heading_path=case_name,
                content="\n".join(line for line in meta_lines if line),
                doc_date=dec_date,
                provenance={"url": url, "heading_path": case_name, "kind": "section"},
            )
        ]
        warnings: list[WarningItem] = []
        inj_count = 0
        for idx, op in enumerate(data["casebody"]["opinions"]):
            if not isinstance(op, dict):
                continue
            op_type = str(op.get("type") or f"opinion-{idx + 1}").title()
            author = str(op.get("author") or "").strip()
            raw_op = str(op.get("text") or "")
            cleaned_op, findings = scan_plain_text(raw_op)
            inj_count += len(findings)
            norm_op = normalize_whitespace(cleaned_op)
            if norm_op:
                op_title = f"{op_type} Opinion ({author})" if author else f"{op_type} Opinion"
                for sec_title, sec_body in _split_legal_opinion_sections(norm_op, op_title):
                    blocks.append(
                        ExtractedBlock(
                            kind="section",
                            title=sec_title,
                            heading_path=f"{case_name} > {sec_title}",
                            content=sec_body,
                            doc_date=dec_date,
                            provenance={"url": url, "heading_path": f"{case_name} > {sec_title}", "kind": "section"},
                        )
                    )
        if inj_count:
            warnings.append(make_warning("injection", f"Quarantined {inj_count} suspicious instruction line(s)."))
        return ExtractedDocument(
            url=url,
            title=case_name,
            doc_date=dec_date,
            blocks=blocks,
            full_text="\n\n".join(b.content for b in blocks if b.content),
            warnings=warnings,
        )

    # 2. Release-cycle list JSON (e.g. endoflife.date/api/<product>.json)
    if isinstance(data, list) and data and isinstance(data[0], dict) and "cycle" in data[0] and "releaseDate" in data[0]:
        product = url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".json")
        headers = ["Cycle", "Release Date", "Latest", "Latest Release Date", "LTS", "EOL", "Support"]
        entries: list[tuple[str, tuple[int, ...], list[str]]] = []
        latest_date: str | None = None
        for entry in data:
            if not isinstance(entry, dict):
                continue
            rdate = str(entry.get("releaseDate") or "")
            if rdate and (latest_date is None or rdate > latest_date):
                latest_date = parse_iso_date(rdate) or latest_date
            cyc = str(entry.get("cycle", ""))
            ver_parts = tuple(int(x) for x in re.findall(r"\d+", cyc)) or (0,)
            lts_val = entry.get("lts", "")
            lts_lbl = "YES (LTS)" if lts_val is True else ("No" if lts_val is False else str(lts_val))
            entries.append((
                rdate,
                ver_parts,
                [
                    cyc,
                    rdate,
                    str(entry.get("latest", "")),
                    str(entry.get("latestReleaseDate", "")),
                    lts_lbl,
                    str(entry.get("eol", "")),
                    str(entry.get("support", "")),
                ],
            ))
        # Sort strictly newest-first by releaseDate then semantic cycle tuple
        entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
        rows = [item[2] for item in entries]
        md = format_table_markdown(headers, rows, meta=f"Release history for {product} (sorted newest first)")
        block = ExtractedBlock(
            kind="table",
            title=f"{product.title()} Release Cycles & Dates",
            heading_path=f"{product.title()} Releases",
            content=md,
            doc_date=latest_date,
            table_header=headers,
            table_rows=rows,
            table_meta=f"Release history for {product}",
            provenance={"url": url, "heading_path": f"{product.title()} Releases", "kind": "table"},
        )
        return ExtractedDocument(
            url=url,
            title=f"{product.title()} Release History",
            doc_date=latest_date,
            blocks=[block],
            full_text=md,
        )

    return None
