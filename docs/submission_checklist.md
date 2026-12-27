# Submission Checklist — Hack the Flame 2.0

Reference: https://hack.produck.dev/flame/benchmark

## 1. Live Benchmark Run (`MODE=final`)
> **Note:** A scored benchmark run is **not** the Flame project hand-in. `MODE=final` locks **one** non-void official submission per team name + IP.

- [x] Official `agent-search/1` HTTP contract implemented strictly (`/find`, `/inspect`, `/open`).
- [x] Unmodified `run-benchmark.sh` present (SHA-256: `5BF5F8FD7E2EDB127A944A6E6DB51AFA4CF689E4E47990A61598F1708CEA298C`).
- [x] Local `MODE=check` passes (`Engine smoke check passed.`).
- [x] Offline unit, randomized table, PDF, evidence intelligence, adversarial, showcase, integration, held-out suites pass (**91/91**).
- [x] 5-baseline comparative evaluation and controlled ablation study executed with real measured outputs (`docs/benchmark_results.md`, `docs/ablation_study.md`).
- [x] Multiple `MODE=practice` runs completed (`4/55 → 8/55 → 13/55 → 16/55` prior to AHER upgrade; latest practice run in progress/documented in `docs/benchmark_results.md`).
- [ ] Optional: Set `SEARCH_API_KEY` (Brave/Tavily/Serper/Exa) in `.env` for broader live web recall.
- [ ] **Only after explicit team approval**, run `MODE=final` once during the finals window.

## 2. Flame Project Hand-In (Separate Deliverable)
- [x] Repository pushed at initial build (`e256970`); **review & approve push** for the Strategic Architecture Upgrade commit on `https://github.com/Lokeswarpj/VeriFetch.git`.
- [ ] Confirm GitHub repository visibility is **Public**.
- [ ] **Demo video (≤ 3 minutes)** — authentic technical-depth script below.
- [x] **Short write-up** — draft below highlighting innovation, depth, ablation evidence, and Produck integration.
- [ ] **Hand-in destination** — confirm official submission link/form with organizers.

## 3. Technical-Depth Demo Video Script (≤ 3:00)
1. **0:00–0:20 — Focused Problem Statement**: Why generic RAG wastes context and misleads agents on financial tables, contradictions, and unverified claims. Focus on **3 deep problems**: token bloat, unsupported claims/citations, and structural loss.
2. **0:20–0:55 — Live Showcase (`/showcase`): Financial Table & Units**: Start `python server.py --port 8787` (**1.92 s** cold start), open `http://127.0.0.1:8787/showcase`, run **Preset: Financial Table** live — point out `rowspan`/`colspan`, `USD in millions`, parenthetical negative `(47.8)`, Evidence Graph `structural` vs `inferred` edges, 10-check Sufficiency Engine, and `CONTRADICTED` vs `SUPPORTED` claim diagnostics (`+47.8` vs `(47.8)`).
3. **0:55–1:30 — Live Showcase: Temporal Amendment & Prompt Injection**: Run **Preset: Temporal Amendment** (`SUPERSEDES` edge connecting Ordinance 112/AC suspending 108/AC) and **Preset: Mixed Prompt Injection** (quarantining planted AI review notice while preserving `2027-01-19` deadline and quoted research example).
4. **1:30–2:05 — Official `agent-search/1` Flow**: Show `POST /find` → `POST /inspect` → `POST /open` (exact schemas, immutable `slice_id`, zero extra fields) and unmodified `run-benchmark.sh` printing `Engine smoke check passed.`.
5. **2:05–2:40 — Comparative & Ablation Evidence**: Show measured tables — **100% (15/15)** accuracy at **87.34%** token reduction vs **69.18%** baseline & **56.76%** fixed-512 RAG; ablation proving structure-aware tables (**+21.43 pp**), Evidence Graph (**+7.14 pp**), Sufficiency (**+7.14 pp**), AHER (**-53% tokens**), and Claim Verification (**100% vs 25% naive**).
6. **2:40–3:00 — Honest Results & Produck Integration**: Note real practice progression, limitations (zero-key web recall, OCR availability), and GitHub link.

## 4. Short Write-Up Draft
> **VeriFetch AI** is an evidence intelligence infrastructure layer for autonomous AI agents implementing Produck's Hack the Flame 2.0 `agent-search/1` HTTP contract. Rather than building a broad shallow wrapper or chatbot, we went deep on three interconnected problems: **excessive context consumption**, **unsupported claims/unreliable citations**, and **structural information loss**.
>
> Our architecture introduces five composable deterministic innovations on top of immutable SQLite snapshots: (1) **Adaptive Hierarchical Evidence Retrieval (AHER)** indexing 12 granularities with hybrid BM25 + char-trigram + entity/number/period/header scoring; (2) a **Provenance-Aware Evidence Graph** persisted in SQLite strictly separating `structural` layout edges from evidence-backed `inferred` edges (`SUPERSEDES`, `SUPPORTS`, `CONTRADICTS`); (3) a **10-check Evidence Sufficiency Engine** with bounded graph-guided expansion; (4) **Minimum Sufficient Evidence Capsules (MSEC)** selected greedily via utility per token^0.35 without dropping units, footnotes, or counter-evidence; and (5) **Claim-Grounded Verification** returning `SUPPORTED`, `CONTRADICTED`, `INSUFFICIENT`, or `AMBIGUOUS` across scale, unit, qualifier, bound, fiscal-year, sign, and contrast traps.
>
> **Measured validation:** Across our independent 15-case dev+held-out corpus, upgraded VeriFetch AI achieved **100% accuracy (15/15)** at **87.34% token reduction** (vs 56.76% fixed-512 RAG and 69.18% flat slicing). Our controlled ablation proved every innovation contributes measurably: removing structure-aware tables dropped accuracy **−21.43 pp**, removing the Evidence Graph or Sufficiency Engine dropped **−7.14 pp**, removing AHER more than doubled tokens (`39.1 → 83.4`), and claim verification beat naive lexical overlap **100% vs 25%**. We integrated Produck by aligning strictly with `agent-search/1`, validating via unmodified `run-benchmark.sh` (`MODE=check` & `MODE=practice`), and using the Produck Antigravity plugin/MCP tooling to draw the event theme.
