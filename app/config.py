"""Typed runtime configuration loaded from environment / local .env."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int, minimum: int = 1) -> int:
    if value is None or value.strip() == "":
        return default
    try:
        return max(minimum, int(value.strip()))
    except ValueError:
        return default


def _parse_list(value: str | None, default: tuple[str, ...] = ()) -> tuple[str, ...]:
    if value is None or value.strip() == "":
        return default
    return tuple(item.strip().lower() for item in value.split(",") if item.strip())


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"
    port: int = 8787
    log_level: str = "info"

    search_provider: str = "auto"
    search_api_key: str = field(default="", repr=False)
    search_endpoint: str = ""

    llm_enabled: bool = False
    gemini_api_key: str = field(default="", repr=False)
    gemini_model: str = "gemini-2.5-flash"

    browser_enabled: bool = True
    browser_max_concurrency: int = 2
    browser_timeout_ms: int = 10_000

    http_timeout_ms: int = 8_000
    request_deadline_ms: int = 18_500
    large_source_deadline_ms: int = 55_000
    max_concurrency: int = 8
    max_fetch_bytes: int = 25 * 1024 * 1024
    max_pdf_pages: int = 60
    max_redirects: int = 5

    cache_dir: Path = Path("./data/cache")
    db_path: Path = Path("./data/verifetch.db")
    cache_ttl_seconds: int = 900
    trace_requests: bool = False
    trace_path: Path = Path("./data/traces.jsonl")

    allowed_bench_hosts: tuple[str, ...] = (".sites.hack.produck.dev",)
    allow_local_fixture_hosts: tuple[str, ...] = ()

    user_agent: str = "VeriFetchAI/0.1 (contact@verifetch.local)"

    def resolved_db_path(self) -> Path:
        return self.db_path if self.db_path.is_absolute() else (ROOT_DIR / self.db_path)

    def resolved_cache_dir(self) -> Path:
        return self.cache_dir if self.cache_dir.is_absolute() else (ROOT_DIR / self.cache_dir)

    def resolved_trace_path(self) -> Path:
        return self.trace_path if self.trace_path.is_absolute() else (ROOT_DIR / self.trace_path)


def load_settings(env_file: Path | None = None) -> Settings:
    target_env = env_file if env_file is not None else (ROOT_DIR / ".env")
    if target_env.exists():
        load_dotenv(target_env, override=False)

    return Settings(
        host=os.environ.get("HOST", "127.0.0.1").strip() or "127.0.0.1",
        port=_parse_int(os.environ.get("PORT"), 8787, minimum=1),
        log_level=os.environ.get("LOG_LEVEL", "info").strip().lower() or "info",
        search_provider=os.environ.get("SEARCH_PROVIDER", "auto").strip().lower() or "auto",
        search_api_key=os.environ.get("SEARCH_API_KEY", "").strip(),
        search_endpoint=os.environ.get("SEARCH_ENDPOINT", "").strip(),
        llm_enabled=_parse_bool(os.environ.get("LLM_ENABLED"), False),
        gemini_api_key=os.environ.get("GEMINI_API_KEY", "").strip(),
        gemini_model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
        browser_enabled=_parse_bool(os.environ.get("BROWSER_ENABLED"), True),
        browser_max_concurrency=_parse_int(os.environ.get("BROWSER_MAX_CONCURRENCY"), 2, minimum=1),
        browser_timeout_ms=_parse_int(os.environ.get("BROWSER_TIMEOUT_MS"), 10_000, minimum=1000),
        http_timeout_ms=_parse_int(os.environ.get("HTTP_TIMEOUT_MS"), 8_000, minimum=500),
        request_deadline_ms=_parse_int(os.environ.get("REQUEST_DEADLINE_MS"), 18_500, minimum=1000),
        large_source_deadline_ms=_parse_int(os.environ.get("LARGE_SOURCE_DEADLINE_MS"), 55_000, minimum=2000),
        max_concurrency=_parse_int(os.environ.get("MAX_CONCURRENCY"), 8, minimum=1),
        max_fetch_bytes=_parse_int(os.environ.get("MAX_FETCH_BYTES"), 25 * 1024 * 1024, minimum=1024),
        max_pdf_pages=_parse_int(os.environ.get("MAX_PDF_PAGES"), 60, minimum=1),
        max_redirects=_parse_int(os.environ.get("MAX_REDIRECTS"), 5, minimum=0),
        cache_dir=Path(os.environ.get("CACHE_DIR", "./data/cache")),
        db_path=Path(os.environ.get("DB_PATH", "./data/verifetch.db")),
        cache_ttl_seconds=_parse_int(os.environ.get("CACHE_TTL_SECONDS"), 900, minimum=0),
        trace_requests=_parse_bool(os.environ.get("TRACE_REQUESTS"), False),
        trace_path=Path(os.environ.get("TRACE_PATH", "./data/traces.jsonl")),
        allowed_bench_hosts=_parse_list(
            os.environ.get("ALLOWED_BENCH_HOSTS"),
            (".sites.hack.produck.dev",),
        ),
        allow_local_fixture_hosts=_parse_list(os.environ.get("ALLOW_LOCAL_FIXTURE_HOSTS"), ()),
        user_agent=os.environ.get(
            "USER_AGENT",
            "VeriFetchAI/0.1 (contact@verifetch.local)",
        ).strip(),
    )
