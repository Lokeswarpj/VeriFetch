"""Finite-state async orchestration harness with deadline propagation & graceful fallback."""

from __future__ import annotations

import asyncio
import hashlib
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
from app.extract.html import extract_html_document
from app.extract.normalize import normalize_whitespace
from app.extract.pdf import extract_pdf_document
from app.extract.structure import ExtractedBlock, ExtractedDocument
from app.metrics import MetricsCollector
from app.retrieval.access import AccountSessionManager, classify_html_response
from app.retrieval.browser import BrowserRenderer
from app.retrieval.fetch import AdaptiveFetcher, FetchError
from app.retrieval.url_policy import UnsafeURLError, canonicalize_url, extract_origin, validate_url
from app.safety.injection import scan_plain_text
from app.search.dedupe import deduplicate_candidates
from app.search.providers import SearchRegistry, search_source_url
from app.search.query import analyze_query
from app.search.rank import rank_candidates
from app.slicing import build_snapshot, rank_slices_for_query
from app.storage import SnapshotStore, StoredSnapshot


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
    ) -> None:
        self.settings = settings
        self.store = store
        self.fetcher = fetcher
        self.browser = browser
        self.sessions = sessions
        self.search_registry = search_registry
        self.metrics = metrics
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
                if req.source is not None:
                    raw_cands = await search_source_url(
                        req.source.search_url,
                        req.query,
                        self.fetcher,
                        self.browser,
                        self.sessions,
                        self.settings,
                        account=req.account,
                        deadline_at=deadline,
                    )
                else:
                    # Never forward account credentials to general search providers!
                    raw_cands = await self.search_registry.discover_general(
                        self.fetcher.client,
                        req.query,
                        deadline_at=deadline,
                    )
            except UnsafeURLError as exc:
                self.metrics.record_request("/find", (time.perf_counter() - started) * 1000, error_code="blocked")
                raise EngineError("blocked", str(exc), 403) from exc
            except FetchError as exc:
                code = "blocked" if exc.code == "blocked" else "internal"
                status = 403 if code == "blocked" else 504 if exc.code == "timeout" else 502
                self.metrics.record_request("/find", (time.perf_counter() - started) * 1000, error_code=code)
                raise EngineError(code, str(exc), status) from exc

            deduped = deduplicate_candidates(raw_cands)
            results = rank_candidates(
                deduped,
                intent,
                max_age_days=max_age,
                max_results=10,
                is_site_search=is_site_search,
            )
            self.metrics.record_request("/find", (time.perf_counter() - started) * 1000)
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

            ranked = rank_slices_for_query(snap.slices, req.query, limit=200)
            outline = [
                OutlineSlice(
                    slice_id=sl.slice_id,
                    kind=sl.kind,
                    title=sl.title,
                    tokens=sl.tokens,
                )
                for sl in ranked
            ]
            warnings = list(snap.warnings)
            self.metrics.record_request(
                "/inspect",
                (time.perf_counter() - started) * 1000,
                warning_codes=[w.code for w in warnings],
                cache_hit=cache_hit,
                used_browser=used_browser,
                baseline_tokens=snap.full_tokens,
                returned_tokens=min((s.tokens for s in ranked[:1]), default=0),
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
            return self.store.save_snapshot(snap), False

        ct_l = (res.content_type or "").lower()
        if "text/plain" in ct_l or "application/json" in ct_l:
            raw_txt = res.text or ""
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
            return self.store.save_snapshot(snap), False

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
        return self.store.save_snapshot(snap), used_browser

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
            self.metrics.record_request("/open", (time.perf_counter() - started) * 1000, error_code="not_found")
            raise EngineError("not_found", f"No such slice '{req.slice_id}' for the requested URL and account scope.", 404)

        self.metrics.record_request(
            "/open",
            (time.perf_counter() - started) * 1000,
            warning_codes=[w.code for w in sl.warnings],
            returned_tokens=sl.tokens,
        )
        return OpenResponse(
            slice_id=req.slice_id,
            kind=sl.kind,
            content=sl.content,
            date=sl.doc_date,
            warnings=list(sl.warnings),
        )
