# Architectural & Engineering Decisions (`docs/decisions.md`)

1. **Python 3.12 + FastAPI + Uvicorn foreground server (`server.py --port 8787`)**
   - Python 3.12.10 was selected over 3.14.5 for reliable prebuilt wheels (`pymupdf`, `lxml`, `onnxruntime`/`playwright`).
   - Managed via `uv` into project-local `.venv` with exact versions captured in `requirements.lock`.
   - Zero network calls or model downloads on startup so server binds well under the 30s limit.

2. **Exact `agent-search/1` Pydantic v2 Strict Validation & Custom Error Wrapper**
   - `extra="forbid"` on all contract models prevents undocumented fields from slipping in or out.
   - `StrictInt` rejects booleans and floats for `max_age_days` and `tokens`.
   - Global exception handlers override FastAPI's default `detail` envelope so every error (including malformed JSON and validation failures) emits `{"error": {"code": ..., "message": ...}}` with credential redaction.

3. **Immutable SQLite Snapshots (WAL mode) for `/inspect` → `/open`**
   - `snapshots` + `slices` + `url_latest` separation ensures that re-fetching a modified page creates a new `snapshot_id` without overwriting or invalidating previously returned `slice_id`s.
   - Every snapshot carries `account_scope_hash` (SHA-256 of canonical origin + redacted account identity). Public snapshots (`""`) are readable by anyone; authenticated snapshots are readable strictly by the matching account scope.

4. **Two-Route Discovery Without Hardcoded Practice Answers**
   - When `source.search_url` is provided, discovery is strictly request-scoped to that authorized URL (template → JSON API → HTML `<form>` discovery → `?q=` fallback → bounded Playwright fallback).
   - Otherwise, discovery uses configured API providers (`brave`/`tavily`/`serper`/`exa`/`searxng`) or concurrent zero-key public providers (DuckDuckGo HTML/Lite + authoritative public indexes like IANA/RFC/SEC EDGAR/Python PEPs/PostgreSQL/Wikipedia). `fixture` provider is only active when explicitly selected with `SEARCH_PROVIDER=fixture`.

5. **Strict TLS Verification Always Enabled**
   - During environment recon (system date `2026-12-27`), some public hosts (e.g., `api.github.com`, `en.wikipedia.org`) presented expired TLS certificates under Python OpenSSL while `hack.produck.dev`, `www.iana.org`, `html.duckduckgo.com`, etc. verified cleanly.
   - We **never** set `verify=False`. TLS verification remains strictly enabled everywhere; individual provider errors degrade gracefully with diagnostics.

6. **SSRF Defense with Explicit Narrow Allowlist**
   - All outbound URLs and every manual redirect hop undergo DNS resolution (`socket.getaddrinfo`) and IP classification blocking loopback, private, link-local, metadata (`169.254.169.254`), multicast, reserved, and unspecified addresses.
   - Only explicitly configured suffixes in `ALLOWED_BENCH_HOSTS` (default `.sites.hack.produck.dev`) or exact test-only `ALLOW_LOCAL_FIXTURE_HOSTS` bypass private-IP checks.

7. **Two-Stage Contextual Prompt Injection Defense**
   - Stage 1 runs before DOM stripping to catch hidden CSS/attribute text, HTML comments, zero-width obfuscation, and base64-encoded instruction payloads.
   - Stage 2 evaluates visible text and user-generated sections to quarantine live override directives while preserving **quoted research examples** (`<blockquote>`, `<code>`, quoting verbs) and **legitimate operational deadlines**.

8. **Deterministic Core; Optional LLM Disabled by Default**
   - `LLM_ENABLED=false` by default; no API key required for startup, offline tests, or core retrieval/ranking/slicing/safety. No credentials or `account` objects are ever sent to any model or general search provider.

9. **No Automated `MODE=practice`, `MODE=final`, or `git push`**
   - Practice runs consume team quota (50/team+IP) and require participant identity; final locks 1 official submission. Public push requires explicit approval.
