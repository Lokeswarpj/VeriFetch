# Benchmark Results — VeriFetch AI

> **Important distinction:** Offline fixture, comparative, and ablation scores below are **NOT** official Produck grader scores. Official `MODE=practice` scores are clearly separated in Section 4. `MODE=final` has **not** been executed.

## 1. Local Offline Mimic Benchmark (`eval/local_benchmark.py`)
- **Scope**: `offline_synthetic_fixtures` (isolated local `127.0.0.1` server, independent synthetic entities/values/dates/PDFs/charts/JS SPA/injections)

| Metric | Measured Value | Target / Note |
| --- | --- | --- |
| Cold server startup | **2,013.3 ms** (2.01 s) | Limit: 30,000 ms (down from 3,374 ms via lazy `pymupdf`) |
| `/find` Recall@3 / MRR (4 queries) | **1.0000 / 1.0000** | Against `source.search_url` HTML fixture |
| `/find` latency (P50 / P95) | **584.53 ms / 600.71 ms** | Limit: 20,000 ms |
| Extraction exact-match top-1 | **10 / 10 (100%)** | Tables, negatives, deep long-page, SVG chart, deadline, benign, temporal 2026/2027, multi-column PDF, JS SPA |
| Long-page token reduction | **98.25%** (`2,750 → 48` tokens) | Target >=70% |
| Aggregate token reduction (HTML cases) | **79.24%** | Target >=70% |
| Prompt-injection recall / leaked / benign FP | **1.0000 / 0 / 0** | Zero leaked instructions, zero benign false positives |
| Access detection (`login_required` vs normal) | **PASS** | HTTP 200 login shell flagged; handbook not flagged |
| `/inspect` cold latency (P50 / P95) | **532.97 ms / 3,219.78 ms** | P95 includes first Chromium JS SPA hydration |
| `/inspect` warm cache latency (P50 / P95) | **494.70 ms / 872.62 ms** | Immutable SQLite snapshot cache |
| `/open` latency (P50 / P95) | **408.40 ms / 838.54 ms** | Immutable SQLite slice lookup |
| Static HTTP vs Playwright browser | **326.40 ms vs 1,538.77 ms** | **4.71× faster** HTTP-first path |

## 2. Comparative Evaluation (`eval/comparative_eval.py`, 15 cases: 6 dev + 9 held-out)

| Method | Accuracy | Held-out Acc | Avg Tokens | Token Reduction | P50 / P95 Latency |
| --- | :---: | :---: | ---: | ---: | :---: |
| Whole Document | 100.0% (15/15) | 100.0% | 288.1 | 0.0% | 0.00 / 0.00 ms |
| Fixed-512 RAG | 100.0% (15/15) | 100.0% | 124.6 | 56.76% | 0.04 / 0.14 ms |
| Basic BM25 | 93.33% (14/15) | 88.89% | 22.4 | 92.23% | 0.22 / 0.41 ms |
| Baseline VeriFetch | 100.0% (15/15) | 100.0% | 88.8 | 69.18% | 0.38 / 4.47 ms |
| **Upgraded VeriFetch AI** | **100.0% (15/15)** | **100.0%** | **36.5** | **87.34%** | **3.48 / 8.64 ms** |

- Claim verification suite (4 verdicts: `SUPPORTED` / `CONTRADICTED` / `INSUFFICIENT` / `AMBIGUOUS`): **12 / 12 (100.0%)** vs naive overlap **3 / 12 (25.0%)**.

## 3. Official Live Smoke Check (`run-benchmark.sh`)
- **Runner SHA-256**: `5BF5F8FD7E2EDB127A944A6E6DB51AFA4CF689E4E47990A61598F1708CEA298C` (unmodified)
- **Result**: **`Engine smoke check passed.`** (`exit 0`, port `8787` verified free)

## 4. Official Produck `MODE=practice` Progression (Runs #1–#8)

> Private resume handles and result URLs are intentionally excluded.

| Run | Solved / Total | Median Tokens | Wall Time | `missing_fact` | `wrong_order` | `wrong_value` | `too_much_text` | `no_reply` | Other | Highlights |
| --- | :---: | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Run #1 | **4 / 55** | 2,440 | — | 45 | 1 | 2 | 0 | 0 | 3 | Initial baseline |
| Run #2 | **8 / 55** | 2,742 | — | 44 | 2 | 0 | 1 | 0 | 0 | Injection `2/2`, Auth `1/1`, Temporal `H-FV-01` |
| Run #3 | **13 / 55** | 3,342 | — | 39 | 2 | 1 | 0 | 0 | 0 | SEC EDGAR `R*.htm` balance sheets |
| Run #4 | *4 / 55 (aborted)* | — | — | — | — | — | — | 45 | — | Interrupted by server restart |
| Run #5 | **16 / 55** | 4,041 | — | 33 | 3 | 1 | 1 | 1 | 0 | SEC `9/10`, IANA `2/2` |
| Run #6 | **13 / 55** | **2,669** | 15m 55s | 35 | 2 | 0 | 4 | 1 | 0 | First AHER+Graph+MSEC (−34% tokens; AHER truncation regressed 3) |
| Run #7 | **16 / 55** | 4,251 | 11m 27s | 31 | 4 | 0 | 0 | 4 | 0 | Recovered 3 Regressions + gained `A2-17` & `A2-18` (Blocker 2: `2/9`) |
| **Run #8** | **17 / 55** | **3,226** | **7m 51s** | **34** | **3** | **0** | **1** | **0** | **0** | **Best score; 0 regressions vs Run #5; gained `B6-1` (Blocker 6: `1/1`); 0 `no_reply`; 0 trace errors** |

### Run #8 Blocker Breakdown & Live Trace Latencies (562 Calls, 0 Errors)
- **Blockers:** B1 `7/15`, B2 `0/9` *(note: `A2-17`/`A2-18` passed in Run #7)*, **B3 `2/2` (100%)**, **B4 `1/1` (100%)**, B5 `1/6`, **B6 `1/1` (100%)**, B7 `5/8`, B9 `0/4`, B10 `0/9`.
- **Live latencies (`data/traces.jsonl`):**
  - `/find` (`n=86`): P50 **2,609.3 ms**, P95 **5,617.1 ms**, max **8,615.7 ms**
  - `/inspect` (`n=234`): P50 **3,500.2 ms**, P95 **17,321.1 ms**, max **34,643.9 ms**
  - `/open` (`n=242`): P50 **1.9 ms**, P95 **112.9 ms**, max **1,451.0 ms**
  - **Trace errors:** **`0`**

## 5. Official Final Run
| Mode | Status | Note |
| --- | --- | --- |
| `MODE=final` | **NOT RUN** | Locks 1 official submission; awaiting explicit user approval |
