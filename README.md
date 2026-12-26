# VeriFetch AI

An evidence-first local HTTP search engine for AI agents implementing Produck's official **`agent-search/1`** contract for **Hack the Flame 2.0**.

Instead of dumping 40,000-token web pages or returning chatbot guesses, VeriFetch AI gives external agents three fast, deterministic primitives:

1. **`POST /find`** — Discovers and ranks candidate sources with verified dates, calibrated trust (`0..1`), and concise evidence-grounded fit notes (supporting request-scoped `source.search_url`, role focus, freshness filters, and spam/duplicate penalties).
2. **`POST /inspect`** — Fetches safely (HTTP-first, Playwright JS fallback only when needed), classifies access (HTTP 200 login shell vs normal page, soft-404, challenge), quarantines prompt injections, parses HTML/tables/charts/PDFs into immutable SQLite snapshots, and returns **only a compact query-aware outline + warnings**.
3. **`POST /open`** — Returns the **exact immutable slice** (`section`, `table`, or `chart`) for that `(url, slice_id, account)` scope without re-fetching or substituting newer content.

> Status: Local engine built, lint-clean, **58/58 offline tests passing**, local mimic benchmark passing, and official unmodified `run-benchmark.sh` **`MODE=check` passed**. Official `MODE=practice` and `MODE=final` runs have **not** been initiated.

---

## Architecture

```text
server.py                  # Foreground CLI (--host, --port, --log-level)
app/
├── main.py                # FastAPI app (/find, /inspect, /open, /health) & custom error envelope
├── config.py              # Typed env/.env settings (no secrets logged)
├── contract.py            # Strict Pydantic v2 agent-search/1 models & UTF-8 byte caps
├── harness.py             # Finite-state orchestration, deadline propagation, caching, fallback
├── storage.py             # Transactional SQLite (WAL) immutable snapshots & scoped slices
├── slicing.py             # Deterministic opaque slice IDs & BM25+entity/numeric/date ranking
├── metrics.py             # Privacy-safe local latency/token/cache/retrieval metrics
├── search/
│   ├── query.py           # Intent parser (phrases, years, versions, role, historical/latest)
│   ├── providers.py       # source.search_url (HTML/JSON/JS), API providers, zero-key public fallback
│   ├── dedupe.py          # Canonical URL & snippet-shingle near-duplicate clustering
│   └── rank.py            # Weighted BM25 + provenance + role + freshness - spam ranker
├── retrieval/
│   ├── url_policy.py      # HTTP(S) only, DNS + redirect SSRF defense, narrow allowlist
│   ├── access.py          # Login/JS/soft-404/challenge classifier & isolated account sessions
│   ├── fetch.py           # Async httpx pool, streaming byte cap, 429 Retry-After, ETag 304
│   └── browser.py         # Lazy singleton Playwright Chromium renderer (semaphore-bounded)
├── extract/
│   ├── normalize.py       # ISO date parsing (JSON-LD, meta, <time>, PDF metadata)
│   ├── structure.py       # Shared ExtractedBlock / ExtractedDocument model
│   ├── tables.py          # rowspan/colspan expansion, multi-row headers, units, footnotes
│   ├── html.py            # Heading tree, chrome stripping, SVG & image-only chart handling
│   └── pdf.py             # PyMuPDF multi-column extraction, table detection, scanned fallback
└── safety/
    ├── injection.py       # Two-stage hidden/comment/base64/visible injection quarantine
    ├── provenance.py      # Exact URL/heading/page/row provenance record
    └── verify.py          # Deterministic claim verification (numbers, years, negation)
```

---

## Quickstart (Idempotent Bootstrap)

### Windows (PowerShell)
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
```

### Linux / macOS / Git Bash
```bash
bash scripts/bootstrap.sh
```

Running bootstrap a second time skips healthy installs and prints `idempotent: no changes needed`.

Check prerequisites at any time:
```powershell
.venv\Scripts\python.exe scripts\doctor.py
```

### Start the Server (Foreground)
```powershell
.venv\Scripts\python.exe server.py --port 8787
```
Starts in ~3 seconds with zero network calls or downloads during startup. Health & local metrics: `GET http://127.0.0.1:8787/health`.

---

## Official Contract (`agent-search/1`)

See [docs/official_contract.md](docs/official_contract.md) for the full verified schema.

- **Limits**: `/find` and `/inspect` ≤ **65,536 bytes** UTF-8; `/open` ≤ **262,144 bytes** UTF-8; standard call **20s**; no HTTP redirects.
- **Warnings** (`/inspect`, `/open`): `login_required`, `not_found`, `outdated`, `injection`, `partial`, `other` (`detail` ≤ 300 chars).
- **Errors** (all endpoints): `{ "error": { "code": "unsupported|blocked|not_found|internal", "message": "..." } }` (never FastAPI's `detail` wrapper; secrets redacted).

### Example Calls (`curl`)
```bash
# 1. Discover sources
curl -s http://127.0.0.1:8787/find -H "Content-Type: application/json" \
  -d '{"contract":"agent-search/1","query":"IANA HTTP Status Code Registry","role":"engineering","freshness":null}'

# 2. Inspect page outline (no full-page dump)
curl -s http://127.0.0.1:8787/inspect -H "Content-Type: application/json" \
  -d '{"contract":"agent-search/1","url":"https://www.iana.org/assignments/http-status-codes/http-status-codes.xhtml","query":"Unprocessable Content 422 Too Early 425"}'

# 3. Open exact immutable slice
curl -s http://127.0.0.1:8787/open -H "Content-Type: application/json" \
  -d '{"contract":"agent-search/1","url":"https://www.iana.org/assignments/http-status-codes/http-status-codes.xhtml","slice_id":"<slice_id_from_inspect>"}'
```

---

## Configuration (`.env`)

Copy `.env.example` to `.env` (git-ignored). Key settings:

| Variable | Default | Purpose |
| --- | --- | --- |
| `HOST` / `PORT` | `127.0.0.1` / `8787` | Server bind address |
| `SEARCH_PROVIDER` | `auto` | `auto`, `brave`, `tavily`, `serper`, `exa`, `searxng`, `public`, `fixture` |
| `SEARCH_API_KEY` | *(empty)* | Optional search API key; zero-key public fallback works without it |
| `SEARCH_ENDPOINT` | *(empty)* | Optional SearXNG JSON endpoint |
| `LLM_ENABLED` | `false` | Optional model assistance (never required, never receives `account` or secrets) |
| `BROWSER_ENABLED` | `true` | Headless Chromium fallback strictly for JS shells |
| `ALLOWED_BENCH_HOSTS` | `.sites.hack.produck.dev` | Narrow domain suffix allowed for benchmark test-site auth/search |
| `REQUEST_DEADLINE_MS` | `18500` | Per-request budget safely under the 20s standard call limit |
| `CACHE_TTL_SECONDS` | `900` | Snapshot revalidation TTL (immutable old slices remain openable) |

---

## Tests & Evaluation

Run lint, all offline test suites (unit, adversarial, integration, held-out), and the local mimic benchmark:
```powershell
.venv\Scripts\python.exe scripts\test_all.py
```

Key measured offline results (details in [docs/test_results.md](docs/test_results.md) and [docs/benchmark_results.md](docs/benchmark_results.md)):
- **Ruff lint**: 0 errors
- **Pytest (offline)**: **58 passed, 0 failed**
- **Exact-match top-1 (synthetic benchmark)**: **10/10**
- **Long-page token reduction**: **98.25%** (`2,750 → 48` tokens); aggregate **79.19%**
- **Injection recall / leak / benign FPR**: **1.0 / 0 / 0**
- **Static HTTP-first vs Playwright browser**: **3.77× faster**

---

## Official Benchmark Runner (`run-benchmark.sh`)

```bash
# Local smoke check (does not submit or use quota)
MODE=check PORT=8787 \
  ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  QUERY="IANA HTTP Status Code Registry" \
  bash run-benchmark.sh

# Practice (requires your identity; shares 50 non-void runs per team+IP)
MODE=practice NAME="Your Name" TEAM_NAME="Your Team" EMAIL="you@example.org" \
  ENGINE_NAME="VeriFetch AI" ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  PORT=8787 bash run-benchmark.sh

# Final (ONLY after explicit team approval — locks 1 official submission!)
MODE=final NAME="Your Name" TEAM_NAME="Your Team" EMAIL="you@example.org" \
  ENGINE_NAME="VeriFetch AI" ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  PORT=8787 bash run-benchmark.sh
```

---

## Honest Limitations
- **TLS / public provider variance**: TLS verification is **always enabled** (never disabled). In environments where a public host's certificate is rejected or a zero-key search endpoint throttles (e.g., DDG HTTP 202), configuring a `SEARCH_API_KEY` (Brave/Tavily/Serper/Exa) improves general-web recall.
- **Scanned PDFs & image-only charts**: OCR is not enabled by default; scanned pages and raster-only charts return truthful `partial` warnings instead of guessed values.
- **Prompt-injection defense**: Defense-in-depth heuristic + contextual quoting classifier (no universal guarantee against arbitrary novel phrasing).
- **Local vs official scores**: Offline fixture metrics validate correctness and regressions, **not** hidden Hack the Flame 2.0 final task scores.
- **Hand-in checklist**: See [docs/submission_checklist.md](docs/submission_checklist.md).

## License / Integrity
Built strictly against public documentation, authorized fixtures, and Produck's unmodified `run-benchmark.sh`. Zero hardcoded practice answers, URLs, or benchmark workarounds.
