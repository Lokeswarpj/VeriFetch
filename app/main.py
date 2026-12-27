"""FastAPI application implementing Produck agent-search/1 exactly."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import Settings, load_settings
from app.contract import (
    FindRequest,
    InspectRequest,
    OpenRequest,
    enforce_find_limit,
    enforce_inspect_limit,
    enforce_open_limit,
    make_error_payload,
)
from app.harness import EngineError, VeriFetchHarness
from app.metrics import MetricsCollector
from app.retrieval.access import AccountSessionManager
from app.retrieval.browser import BrowserRenderer
from app.retrieval.fetch import AdaptiveFetcher
from app.search.providers import SearchRegistry
from app.showcase import SHOWCASE_HTML
from app.storage import SnapshotStore
from app.trace import RequestTracer


@dataclass
class AppState:
    settings: Settings
    store: SnapshotStore
    fetcher: AdaptiveFetcher
    browser: BrowserRenderer | None
    sessions: AccountSessionManager
    metrics: MetricsCollector
    harness: VeriFetchHarness


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    store = SnapshotStore(settings.resolved_db_path())
    store.init_schema()
    sessions = AccountSessionManager()
    fetcher = AdaptiveFetcher(settings, sessions)
    browser = BrowserRenderer(settings) if settings.browser_enabled else None
    metrics = MetricsCollector()
    tracer = RequestTracer(settings.resolved_trace_path(), enabled=settings.trace_requests)
    registry = SearchRegistry(settings)
    harness = VeriFetchHarness(
        settings=settings,
        store=store,
        fetcher=fetcher,
        browser=browser,
        sessions=sessions,
        search_registry=registry,
        metrics=metrics,
        tracer=tracer,
    )
    app.state.vf = AppState(
        settings=settings,
        store=store,
        fetcher=fetcher,
        browser=browser,
        sessions=sessions,
        metrics=metrics,
        harness=harness,
    )
    try:
        yield
    finally:
        await fetcher.close()
        if browser is not None:
            await browser.close()
        store.close()


app = FastAPI(title="VeriFetch AI", version="0.1.0", redirect_slashes=False, lifespan=lifespan)


def _json_error(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=make_error_payload(code, message))  # type: ignore[arg-type]


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, exc: RequestValidationError):
    # Never echo raw input values (could contain account passwords/cookies!)
    parts = []
    for err in exc.errors()[:5]:
        loc = ".".join(str(x) for x in err.get("loc", []))
        msg = err.get("msg", "invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    summary = "; ".join(parts) or "Invalid request payload"
    return _json_error("unsupported", summary, 422)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_request: Request, exc: StarletteHTTPException):
    code = "not_found" if exc.status_code == 404 else "unsupported" if exc.status_code in {400, 405, 415, 422} else "blocked" if exc.status_code in {401, 403} else "internal"
    return _json_error(code, str(exc.detail or "Request failed"), exc.status_code)


@app.exception_handler(EngineError)
async def engine_error_handler(_request: Request, exc: EngineError):
    return _json_error(exc.code, str(exc), exc.http_status)


@app.exception_handler(Exception)
async def unhandled_error_handler(_request: Request, _exc: Exception):
    return _json_error("internal", "Internal engine error", 500)


async def _parse_json_body(request: Request):
    raw = await request.body()
    if not raw:
        raise EngineError("unsupported", "Empty JSON request body", 400)
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EngineError("unsupported", "Malformed JSON body", 400) from exc


def _validate_model(model_cls, payload):
    from pydantic import ValidationError

    try:
        return model_cls.model_validate(payload)
    except ValidationError as exc:
        parts = []
        for err in exc.errors()[:5]:
            loc = ".".join(str(x) for x in err.get("loc", []))
            msg = err.get("msg", "invalid value")
            parts.append(f"{loc}: {msg}" if loc else msg)
        raise EngineError("unsupported", "; ".join(parts) or "Invalid request schema", 422) from exc


@app.get("/health")
async def health(request: Request):
    vf: AppState = request.app.state.vf
    return {"status": "ok", "contract": "agent-search/1", "metrics": vf.metrics.snapshot()}


@app.get("/showcase", response_class=HTMLResponse)
async def showcase_page():
    return HTMLResponse(content=SHOWCASE_HTML)


@app.post("/api/showcase/analyze")
async def showcase_analyze(request: Request):
    payload = await _parse_json_body(request)
    if not isinstance(payload, dict):
        raise EngineError("unsupported", "Expected JSON object", 400)
    query = str(payload.get("query") or "").strip()
    if not query:
        raise EngineError("unsupported", "Field 'query' is required.", 400)
    vf: AppState = request.app.state.vf
    result = await vf.harness.analyze_for_showcase(
        query=query,
        url=str(payload.get("url") or ""),
        raw_html=str(payload.get("raw_html") or ""),
        claim=str(payload.get("claim")) if payload.get("claim") else None,
        role=str(payload.get("role")) if payload.get("role") else None,
    )
    return JSONResponse(content=result)


@app.post("/find")
async def find_endpoint(request: Request):
    payload = await _parse_json_body(request)
    req = _validate_model(FindRequest, payload)
    vf: AppState = request.app.state.vf
    resp = await vf.harness.handle_find(req)
    raw = enforce_find_limit(resp)
    return Response(content=raw, media_type="application/json")


@app.post("/inspect")
async def inspect_endpoint(request: Request):
    payload = await _parse_json_body(request)
    req = _validate_model(InspectRequest, payload)
    vf: AppState = request.app.state.vf
    resp = await vf.harness.handle_inspect(req)
    raw = enforce_inspect_limit(resp)
    return Response(content=raw, media_type="application/json")


@app.post("/open")
async def open_endpoint(request: Request):
    payload = await _parse_json_body(request)
    req = _validate_model(OpenRequest, payload)
    vf: AppState = request.app.state.vf
    resp = await vf.harness.handle_open(req)
    raw = enforce_open_limit(resp)
    return Response(content=raw, media_type="application/json")
