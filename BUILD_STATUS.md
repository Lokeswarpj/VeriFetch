# VeriFetch AI — Build Status

Last updated: **2026-12-27 IST**

| Phase / Component | Status | Command / Artifact | Outcome |
| --- | --- | --- | --- |
| Phase 0: Repo inspection & unmodified `run-benchmark.sh` | VERIFIED | `run-benchmark.sh` | SHA-256 `5BF5F8FD7E2EDB127A944A6E6DB51AFA4CF689E4E47990A61598F1708CEA298C` |
| Phase 0: Python 3.12 `.venv`, locked deps & Chromium | VERIFIED | `requirements.lock`, `scripts/doctor.py` | `RESULT: PASS`; 58 pinned packages, Chromium `161.0.8219.4` |
| Phase 1: Official `agent-search/1` HTTP contract | VERIFIED | `server.py`, `app/contract.py`, `app/main.py` | Strict `/find`, `/inspect`, `/open`, byte caps, WAL SQLite snapshots |
| Phase 2: Structure-aware extraction (HTML/tables/PDF/CSV/JSON/charts) | VERIFIED | `app/extract/*`, `app/harness.py` | Lazy `pymupdf`, multi-column PDF, `rowspan`/`colspan`, Wikipedia `#mw-content-text` + bridge links, CSV tables, legal section splitting, `endoflife.date` newest-first |
| Phase 3: Adaptive Hierarchical Evidence Retrieval (AHER) | VERIFIED | `app/evidence/aher.py` | Two-pass non-truncating hierarchy + query-focused top-16 indexing + domain alias expansion |
| Phase 4: Provenance-aware Evidence Graph | VERIFIED | `app/evidence/graph.py`, `app/storage.py` | `structural` vs evidence-backed `inferred` edges; SQLite persistence; offloaded non-blocking `/inspect` path |
| Phase 5: Sufficiency Engine & MSEC Capsules | VERIFIED | `app/evidence/sufficiency.py`, `app/evidence/capsule.py` | 10 deterministic checks, bounded expansion, guarded promotion & Pass-2 recovery |
| Phase 6: Claim Verification & Safety/Access | VERIFIED | `app/safety/verify.py`, `app/safety/injection.py`, `app/retrieval/access.py` | 4-verdict verifier (`12/12`), injection quarantine (`2/2` live), login wall (`1/1` live) |
| Phase 7: Privacy-safe tracing & Technical Showcase | VERIFIED | `app/trace.py`, `app/showcase.py` | Secret-redacted `TRACE_REQUESTS=1` JSONL logging; `GET /showcase`, `POST /api/showcase/analyze` |
| Phase 8: Local tests, comparative & ablation evals | VERIFIED | `scripts/doctor.py`, `eval/*`, `tests/*` | Ruff 0 errors; **103/103 pytest**; comparative **15/15 (87.34% red)**; ablation **14/14**; local mimic **10/10 (98.25% long-page red, 4.71× HTTP speedup)** |
| Phase 9: Official `MODE=check` smoke run | VERIFIED | `bash run-benchmark.sh` (`MODE=check`) | `Engine smoke check passed.` (`rc=0`) |
| Phase 10: Official `MODE=practice` Runs #1–#8 | VERIFIED | `docs/benchmark_results.md`, `docs/failure_analysis.md` | **4 → 8 → 13 → 16 → 13 → 16 → 17/55** (0 regressions vs Run #5, 0 `no_reply`, 0 trace errors, **7m51s** runtime, **3,226** median tokens) |
| External: `MODE=final` & `git push` | BLOCKED (awaiting explicit approval) | `run-benchmark.sh` / `git push` | Final locks 1 official submission; public push requires user approval |
