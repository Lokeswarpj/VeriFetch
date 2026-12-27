# Controlled Ablation Study — VeriFetch AI

Executed via `eval/ablation_eval.py` across 14 answerable retrieval cases (from the 15-case independent comparative corpus) plus 12 claim-verification cases.

## 1. Retrieval Architecture Ablations

| Variant | Exact-Match Accuracy | Hits | Avg Tokens | Token Reduction | Sufficiency Rate | P50 / P95 Latency |
| --- | :---: | :---: | ---: | ---: | :---: | :---: |
| **Full VeriFetch AI (AHER + Graph + Sufficiency + MSEC + Tables)** | **100.0%** | **14 / 14** | **39.1** | **86.84%** | **100.0%** | **2.87 / 8.00 ms** |
| w/o AHER hierarchical slicing | 100.0% | 14 / 14 | 83.4 | 71.91% | 0.0% | 0.37 / 1.56 ms |
| w/o Evidence Graph expansion | 92.86% | 13 / 14 | 27.2 | 90.84% | 100.0% | 0.39 / 1.85 ms |
| w/o Evidence Sufficiency checks | 92.86% | 13 / 14 | 24.1 | 91.87% | 0.0% | 0.00 / 0.00 ms |
| w/o Structure-aware tables | 78.57% | 11 / 14 | 57.0 | 80.81% | 92.86% | 3.35 / 5.70 ms |

## 2. Claim Verification Ablation (12 Cases)

| Variant | Correct / Total | Accuracy |
| --- | :---: | :---: |
| **Full deterministic 4-verdict verifier** | **12 / 12** | **100.0%** |
| w/o verification (naive lexical overlap) | 3 / 12 | 25.0% |

## 3. Key Findings
- **Structure-aware tables** yield the single largest accuracy gain (**+21.43 pp**, `78.57% → 100.0%`) while simultaneously cutting tokens (`57.0 → 39.1`).
- **AHER hierarchical slicing** cuts token consumption more than **2×** (`83.4 → 39.1` tokens, `+14.93 pp` token reduction) without sacrificing exact-match accuracy.
- **Evidence Graph & Sufficiency checks** each prevent silent under-retrieval (**+7.14 pp**, `92.86% → 100.0%`).
- **Deterministic claim verification** improves accuracy by **+75.0 pp** over naive lexical overlap on scale/unit/qualifier/bound/FY/polarity traps.
- **Performance optimization (Run #7 → Run #8):** Offloading query-focused AHER/Graph/Capsule execution to `asyncio.to_thread()` and disabling O(N²) claim-pair checks on the hot `/inspect` path reduced ablation P50 latency **17.37 → 2.87 ms (6.0×)** and P95 **83.06 → 8.00 ms (10.4×)**, and cut full 55-task official `MODE=practice` wall time from **15m 55s → 7m 51s**.
