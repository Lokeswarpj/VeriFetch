# VeriFetch AI — Architecture Overview

VeriFetch AI is an **Evidence Intelligence Infrastructure Layer** for autonomous AI agents implementing Produck's official `agent-search/1` HTTP contract (`POST /find`, `POST /inspect`, `POST /open`). Rather than returning whole-page dumps or chatbot summaries, it constructs a multi-granularity evidence hierarchy, a provenance-aware Evidence Graph, deterministic sufficiency checks, Minimum Sufficient Evidence Capsules (MSEC), and claim-grounded verification behind strict immutable snapshots.

## 1. System Architecture

```mermaid
flowchart TD
    A["Agent / Produck Runner"] --> B["FastAPI Server (server.py / app/main.py)<br/>agent-search/1 Strict Contract + Byte Caps"]
    B --> C["Adaptive Runtime Harness (app/harness.py)"]
    C --> D["1. Query & Evidence Intent Analyzer<br/>(app/search/query.py, app/evidence/aher.py)"]
    D --> E["2. Multi-Source Discovery & Ranking<br/>(source.search_url, APIs, SEC EDGAR, Caselaw,<br/>IETF Datatracker, PEPs, endoflife.date, ACL, Wiki)"]
    E --> F["3. Adaptive Retrieval & Security<br/>(HTTP-first, SSRF DNS/redirect guard, Scoped Auth,<br/>Playwright JS fallback, 2-stage Injection Quarantine)"]
    F --> G["4. Structure-Aware Extraction<br/>(HTML tables, nested/merged, units/currency/periods,<br/>multi-col/split-table PDF, SVG charts, JSON APIs)"]
    G --> H["5. Immutable SQLite Store (WAL)<br/>(snapshots, slices, url_latest,<br/>evidence_nodes, evidence_edges)"]
    H --> I["6. AHER + Provenance Evidence Graph<br/>(12 granularities; structural vs inferred edges)"]
    I --> J["7. Sufficiency Engine + MSEC Selection<br/>(10 deterministic checks, bounded expansion,<br/>greedy utility/token^alpha selection)"]
    J --> K["8. Claim-Grounded Verification<br/>(SUPPORTED / CONTRADICTED / INSUFFICIENT / AMBIGUOUS)"]
    K --> L["Official /find, /inspect, /open Replies<br/>+ Additive /showcase Diagnostics UI"]
```

## 2. 14-Stage Adaptive Runtime Harness (`app/harness.py`)

1. **Input validation & deadline budgeting** — strict Pydantic `agent-search/1` schemas, secret redaction, no redirects, `REQUEST_DEADLINE_MS=18500` (<20s judge cap).
2. **Query intent analysis** — classifies `claim_verification`, `comparison`, `number`, `date`, `version_specific`, `multi_step`, or `fact`, plus role/freshness/period/version slots.
3. **Source discovery** — request-scoped `source.search_url` (HTML, JSON, `<form>`, Playwright JS fallback) or concurrent API/public authoritative sources.
4. **Source ranking & deduplication** — canonical URL dedupe, near-duplicate shingling, BM25 + entity/period/version + role + provenance + freshness − SEO listicle penalties.
5. **HTTP-first retrieval** — async connection pooling, streaming byte caps (25 MiB), ETag/Last-Modified conditional GET, bounded 429/5xx retries, SSRF DNS/redirect validation, strict TLS `verify=True`.
6. **Access classification & scoped auth** — distinguishes `ok`, `auth_required` (including short HTTP 200 login shells without password inputs), `forbidden`, `challenge`, `soft_404`, `js_shell`, `unsupported_media`. Scoped cookie/form sessions isolated by `(origin, account_scope_hash)`.
7. **Adaptive browser fallback** — Playwright Chromium invoked strictly for true JS shells when deadline permits (**4.35× faster** HTTP-first path on static pages).
8. **Prompt-injection defense** — two-stage quarantine stripping HTML comments, hidden DOM, zero-width obfuscation, base64 payloads, and AI-targeted planted review notices while preserving real deadlines, quoted research examples, and RFC normative prose.
9. **Structure-aware extraction** — semantic HTML tables (`rowspan`/`colspan`, multi-row headers, nested tables, units, currency, periods, restated markers, parenthetical negatives, footnotes), SVG charts, lazy-loaded PyMuPDF multi-column & split-table PDFs, and structured JSON extractors (`static.case.law`, `endoflife.date`).
10. **Immutable snapshot persistence** — deterministic `snapshot_id` & `slice_id` coordinates stored transactionally in SQLite WAL (`snapshots`, `slices`, `url_latest`).
11. **AHER hierarchy & Evidence Graph construction** — persisted alongside immutable snapshots in `evidence_nodes` and `evidence_edges`.
12. **Hybrid evidence retrieval** — BM25 + char-trigram similarity + phrase + entity + numeric + period + heading/header + negation/qualifier + granularity fit.
13. **Sufficiency check, bounded graph expansion & MSEC selection** — 10 deterministic completeness checks, bounded 3-hop graph expansion (headers, units, footnotes, `SUPERSEDES`, `CONTRADICTS`), greedy budget-constrained utility maximization.
14. **Contract validation & privacy-safe observability** — exact UTF-8 byte-limit checks (64 KiB `/find`/`/inspect`, 256 KiB `/open`), zero undocumented fields, redacted error envelopes.

## 3. SQLite Storage Schema (`app/storage.py`)

| Table | Purpose |
| --- | --- |
| `snapshots` | Immutable document versions keyed by `snapshot_id = sha256(canonical_url \| account_scope_hash \| content_hash)[:24]` |
| `slices` | Immutable addressable slices (`section`, `table`, `chart`) strictly scoped by `account_scope_hash` |
| `url_latest` | Mutable TTL/ETag/Last-Modified pointer (never deletes old immutable slices) |
| `evidence_nodes` | Persisted AHER multi-granularity nodes linked to `snapshot_id` and `slice_id` |
| `evidence_edges` | Persisted provenance-aware graph edges (`origin`: `structural` \| `inferred`, `evidence_note`) |

## 4. Technical Showcase (Additive)

- `GET /showcase` — interactive inspection UI rendered from [app/showcase.py](../app/showcase.py).
- `POST /api/showcase/analyze` — invokes `VeriFetchHarness.analyze_for_showcase()` directly on live URLs or pasted HTML, returning real token reduction, latency breakdowns, AHER nodes, `structural` vs `inferred` graph edges, sufficiency checks, capsule text, tables, and claim verification verdicts.
