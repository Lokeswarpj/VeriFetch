# VeriFetch AI — Evidence Intelligence Infrastructure for AI Agents

An evidence-first local HTTP search engine implementing Produck's official **`agent-search/1`** contract for **Hack the Flame 2.0**.

Rather than building a broad shallow wrapper or chatbot, VeriFetch AI concentrates engineering depth on **three interconnected core problems**:

1. **Excessive context consumption** — Adaptive Hierarchical Evidence Retrieval (AHER) & Minimum Sufficient Evidence Capsules (MSEC).
2. **Unsupported claims & unreliable citations** — Provenance-Aware Evidence Graph, 10-check Evidence Sufficiency Engine, and deterministic Claim-Grounded Verification.
3. **Structural information loss** — Semantic HTML table extraction (`rowspan`/`colspan`, nested tables, units, currency, periods, parenthetical negatives, footnotes), SVG charts, and multi-column/split-table PDFs.

---

## Measured Highlights (Offline Independent Corpus — NOT Official Final Score)

| Metric | Measured Value | Baseline Comparison |
| --- | :---: | --- |
| Cold server startup | **1,916.9 ms** (1.92 s) | Down 43% from 3,374.1 ms (lazy `pymupdf`) |
| HTTP-first vs Playwright browser | **4.35× faster** | `355.63 ms` vs `1,547.07 ms` |
| Comparative accuracy (`dev` + `heldout`, 15 cases) | **100.0% (15/15)** | Basic BM25: `93.33%` (14/15) |
| Token reduction (comparative corpus) | **87.34%** (`288.1 → 36.5` tok) | Baseline VeriFetch: `69.18%`; Fixed-512 RAG: `56.76%` |
| Long-page token reduction (`local_benchmark.py`) | **98.25%** (`2,750 → 48` tok) | Target: ≥70% |
| Claim verification (12 numerical/unit/qualifier traps) | **100.0% (12/12)** | Naive keyword overlap: **25.0% (3/12)** (+75 pp) |
| Prompt-injection recall / leak / benign FP | **1.0 / 0 / 0** | Preserves real deadlines & quoted examples |
| Automated offline regression suite | **91 / 91 passed** | Ruff lint: **0 errors** |
| Official `MODE=check` smoke test | **PASS** | `Engine smoke check passed.` |

See [docs/ablation_study.md](docs/ablation_study.md) and [docs/benchmark_results.md](docs/benchmark_results.md) for full measured tables and live `MODE=practice` progression.

---

## Architecture

```text
server.py                     # Foreground CLI (--host, --port, --log-level)
app/
├── main.py                   # FastAPI (/find, /inspect, /open, /health, /showcase) & error envelope
├── config.py                 # Typed env/.env settings (no secrets logged)
├── contract.py               # Strict Pydantic v2 agent-search/1 models & UTF-8 byte caps
├── harness.py                # 14-stage adaptive runtime harness, deadlines, caching, showcase API
├── showcase.py               # Additive live Technical Showcase UI (GET /showcase)
├── storage.py                # Transactional SQLite WAL (snapshots, slices, url_latest, evidence_nodes/edges)
├── slicing.py                # Deterministic opaque slice IDs, atomic tables & query-aware outline previews
├── metrics.py                # Privacy-safe local latency/token/cache/retrieval metrics
├── evidence/                 # NEW: Core Evidence Intelligence Layer
│   ├── aher.py               # 12-granularity AHER tree, intent analyzer & hybrid retrieval
│   ├── graph.py              # Provenance-aware Evidence Graph (structural vs inferred edges)
│   ├── sufficiency.py        # 10-check deterministic Evidence Sufficiency Engine + bounded expansion
│   └── capsule.py            # Minimum Sufficient Evidence Capsules (greedy utility/token^0.35)
├── search/
│   ├── query.py              # Intent parser (phrases, FY years, versions, roles, historical/latest)
│   ├── providers.py          # source.search_url, APIs & official zero-key sources (SEC EDGAR, Caselaw, IETF, PEPs, ACL, Docs)
│   ├── dedupe.py             # Canonical URL & snippet-shingle near-duplicate clustering
│   └── rank.py               # Primary-over-secondary, role, freshness, originality & anti-listicle ranker
├── retrieval/
│   ├── url_policy.py         # HTTP(S) only, DNS + redirect SSRF defense, narrow bench allowlist
│   ├── access.py             # Login shell / JS shell / soft-404 / challenge classifier & scoped sessions
│   ├── fetch.py              # Async httpx pool, streaming 25 MiB cap, 429 Retry-After, ETag 304
│   └── browser.py            # Lazy singleton Playwright Chromium renderer (semaphore-bounded)
├── extract/
│   ├── normalize.py          # Verified ISO date parsing (JSON-LD, meta, <time>, PDF metadata)
│   ├── structure.py          # Extended ExtractedBlock (units, currency, periods, footnotes, chart_data)
│   ├── tables.py             # rowspan/colspan, nested tables, financial metadata, row slicing
│   ├── html.py               # Heading tree, wiki cutoff, SEC XBRL unwrapping, SVG charts, link preservation
│   └── pdf.py                # Lazy PyMuPDF: multi-column, header/footer strip, split-table stitching, rotation
└── safety/
    ├── injection.py          # Two-stage hidden/comment/base64/review quarantine (zero RFC false positives)
    ├── provenance.py         # Exact URL/heading/page/row provenance record
    └── verify.py             # SUPPORTED/CONTRADICTED/INSUFFICIENT/AMBIGUOUS deterministic verifier
```

---

## Quickstart & Technical Showcase

### Bootstrap (Idempotent)
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\bootstrap.ps1   # Windows
bash scripts/bootstrap.sh                                                   # Linux / macOS / Git Bash
```
Verify prerequisites: `.venv\Scripts\python.exe scripts\doctor.py`

### Start the Foreground Server
```powershell
.venv\Scripts\python.exe server.py --port 8787
```
- **Official API:** `POST /find`, `POST /inspect`, `POST /open` (`agent-search/1`, zero extra fields)
- **Health & Metrics:** `GET http://127.0.0.1:8787/health`
- **Live Technical Showcase:** `http://127.0.0.1:8787/showcase` — inspect real AHER nodes, `structural` vs `inferred` Evidence Graph edges, 10-check Sufficiency Engine, MSEC capsules, financial tables, claim verification verdicts, token reduction %, and measured latencies.

---

## Reproducible Testing & Evaluations

```powershell
# Lint & full offline regression suite (91 tests)
.venv\Scripts\python.exe -m ruff check app server.py scripts tests eval
.venv\Scripts\python.exe -m pytest -m "not live" -v

# Local mimic benchmark (end-to-end /find -> /inspect -> /open + HTTP vs browser)
.venv\Scripts\python.exe eval\local_benchmark.py

# 5-baseline comparative evaluation (dev + held-out)
.venv\Scripts\python.exe eval\comparative_eval.py

# 6-variant controlled ablation study
.venv\Scripts\python.exe eval\ablation_eval.py
```

---

## Official Benchmark Runner (`run-benchmark.sh`)

```bash
# Smoke check (unmodified runner, zero quota used)
MODE=check PORT=8787 ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  QUERY="IANA HTTP Status Code Registry" bash run-benchmark.sh

# Practice run (shares 50 non-void runs per team+IP)
MODE=practice NAME="Your Name" TEAM_NAME="Your Team" EMAIL="you@example.org" \
  ENGINE_NAME="VeriFetch AI" ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  PORT=8787 bash run-benchmark.sh

# Final run (ONLY with explicit approval — locks 1 official submission!)
MODE=final NAME="Your Name" TEAM_NAME="Your Team" EMAIL="you@example.org" \
  ENGINE_NAME="VeriFetch AI" ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  PORT=8787 bash run-benchmark.sh
```

---

## Documentation Index

- [BUILD_STATUS.md](BUILD_STATUS.md) — tracked phase-by-phase checklist
- [docs/architecture.md](docs/architecture.md) — system diagram, 14-stage harness & SQLite schema
- [docs/innovation.md](docs/innovation.md) — deep technical write-up of all 6 innovations
- [docs/official_contract.md](docs/official_contract.md) — verified `agent-search/1` schema
- [docs/test_matrix.md](docs/test_matrix.md) & [docs/test_results.md](docs/test_results.md) — coverage & real test outputs
- [docs/benchmark_results.md](docs/benchmark_results.md) — comparative eval, local mimic, `MODE=check` & `MODE=practice`
- [docs/ablation_study.md](docs/ablation_study.md) — controlled ablation table & takeaways
- [docs/submission_checklist.md](docs/submission_checklist.md) — 3-minute demo script, write-up & hand-in checklist

---

## Honest Limitations
- **Zero-key public search variance:** Without a `SEARCH_API_KEY` (Brave/Tavily/Serper/Exa), general open-web recall depends on public APIs (SEC EDGAR, Harvard Caselaw, Cornell LII, IETF Datatracker, Python PEPs, `endoflife.date`, ACL Anthology, official docs, Wikipedia/Wikisource). TLS verification always remains strictly enabled (`verify=True`).
- **Scanned PDFs & raster charts:** Optional Tesseract OCR is used only when `tesseract` is installed locally; otherwise scanned pages and image-only charts emit truthful `partial` warnings without guessing values.
- **Prompt-injection defense:** Defense-in-depth deterministic quarantine (no universal guarantee against arbitrary novel phrasing).
- **Offline vs official scores:** Comparative/ablation metrics validate engineering depth on independent fixtures, **not** hidden Hack the Flame 2.0 final task scores.
