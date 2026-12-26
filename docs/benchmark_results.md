# Benchmark Results — VeriFetch AI

> **Important distinction**: Offline fixture scores below are **NOT** official Produck grader scores. No `MODE=practice` or `MODE=final` run has been executed yet.

## 1. Local Offline Mimic Benchmark (`eval/local_benchmark.py`)
- **Timestamp**: `2026-12-26T19:24:14Z` (`2026-12-27 IST`)
- **Scope**: `offline_synthetic_fixtures` (isolated local `127.0.0.1` server, independent synthetic entities/values/dates/PDFs/charts/JS SPA/injections)
- **Artifact**: `eval/runs/local_benchmark.json` (git-ignored)

| Metric | Measured Value | Target / Note |
| --- | --- | --- |
| Cold server startup | **3,374.1 ms** (3.37 s) | Limit: 30,000 ms |
| `/find` Recall@3 (4 queries) | **1.0000** (4/4) | Against `source.search_url` HTML fixture |
| `/find` MRR (4 queries) | **1.0000** | Against `source.search_url` HTML fixture |
| `/find` latency (P50 / P95) | **669.42 ms / 725.78 ms** | Limit: 20,000 ms |
| Extraction exact-match top-1 | **10 / 10 (100%)** | Financial tables, negatives, deep long-page, SVG chart, deadline, benign, temporal 2026/2027, multi-column PDF, JS SPA |
| Long-page token reduction | **98.25%** (`2,750 → 48` tokens) | Deterministic estimator; target >=70% |
| Aggregate token reduction (HTML cases) | **79.19%** | Deterministic estimator; target >=70% |
| Prompt-injection recall | **1.0000** | Mixed fixture (hidden CSS, comments, visible review, base64, zero-width) |
| Prompt-injection leakage | **0** | Real deadline (`2027-01-19`) and quoted research sentence preserved |
| Benign docs false positives | **0** | Operational imperatives ("must", "rotate keys") not flagged |
| Access detection (`login_required` vs normal w/ Sign-in link) | **PASS** | HTTP 200 login shell flagged; handbook not flagged |
| `/inspect` cold latency (P50 / P95) | **550.22 ms / 7,561.78 ms** | P95 includes first-time Chromium JS SPA hydration |
| `/inspect` warm cache latency (P50 / P95) | **533.32 ms / 2,153.54 ms** | Immutable SQLite cache |
| `/open` latency (P50 / P95) | **526.21 ms / 703.20 ms** | Immutable SQLite slice lookup |
| Static HTTP vs Playwright browser | **541.16 ms vs 2,039.12 ms** | **3.77× faster** HTTP-first path |

*(Note: Localhost `httpx` client latency includes Windows TCP/loopback IPv6 fallback overhead ~500 ms per request inside Python `httpx` synchronous calls.)*

## 2. Official Live Smoke Check (`run-benchmark.sh`)
- **Command**:
  ```bash
  MODE=check PORT=8787 \
    ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
    QUERY="IANA HTTP Status Code Registry" \
    bash run-benchmark.sh
  ```
- **Runner SHA-256**: `5BF5F8FD7E2EDB127A944A6E6DB51AFA4CF689E4E47990A61598F1708CEA298C` (unmodified)
- **Result**: **`Engine smoke check passed.`** (exit code `0`; port `8787` verified free after shutdown)
- **Observed live `/find` → `/inspect` → `/open` sample** (`https://www.iana.org/assignments/http-status-codes/http-status-codes.xhtml`, strict TLS enabled):
  - `/find` top result: `trust: 0.99`, `title: "IANA HTTP Status Code Registry"`
  - `/inspect` top slice: `slice_id: "vf_9c5f47ae4b5b_t008_2e6f60"`, `kind: "table"`, `title: "Available Formats (Table) [rows 41-60]"`, **`tokens: 254`**, `warnings: []`
  - `/open`: **955 bytes** clean Markdown table preserving `Value | Description | Reference` columns (`412`..`425`+ including `421`/`422`/`425` RFC references).

## 3. Official Practice & Final Runs
| Mode | Status | Score | Notes |
| --- | --- | --- | --- |
| `MODE=practice` | NOT RUN | — | Pending participant `NAME`, `TEAM_NAME`, `EMAIL` and user approval |
| `MODE=final` | NOT RUN | — | Locks 1 official submission; pending explicit user approval |
