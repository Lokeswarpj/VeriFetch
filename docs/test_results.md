# Test Results — VeriFetch AI

Last updated: **2026-12-27 IST**

| Suite / Command | Result | Key Metrics |
| --- | --- | --- |
| `ruff check app server.py scripts tests eval` | **PASS** | `All checks passed!` (0 errors) |
| `pytest -m "not live" -q` | **PASS** | **103 passed**, 0 failed (unit, integration, adversarial, showcase, resilience, Run #5/#6 recovery & generalization) |
| `scripts/doctor.py` | **PASS** | `RESULT: PASS`; unmodified `run-benchmark.sh` SHA-256 verified |
| `eval/local_benchmark.py` | **PASS** | **10/10** exact-match, startup **2,013.3 ms**, long-page reduction **98.25%**, aggregate **79.24%**, injection recall **1.0** / leaked **0** / FP **0**, **4.71×** HTTP-vs-browser speedup |
| `eval/comparative_eval.py` | **PASS** | Upgraded VeriFetch **15/15 (100.0%)**, held-out **100.0%**, **87.34%** token reduction, P50 **3.48 ms** / P95 **8.64 ms**; claim verifier **12/12 (100.0%)** |
| `eval/ablation_eval.py` | **PASS** | Full **14/14 (100.0%)**, **86.84%** token reduction, **100.0%** sufficiency, P50 **2.87 ms** / P95 **8.00 ms** |
| `MODE=check` (`run-benchmark.sh`) | **PASS** | `Engine smoke check passed.` (`exit 0`, port 8787 free) |
| `MODE=practice` #8 | **PASS (best)** | **17/55** (0 regressions vs Run #5, gained `B6-1`, 0 `no_reply`, 0 trace errors, **7m 51s**, median tokens **3,226**) |
