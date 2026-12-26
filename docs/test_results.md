# Test Results — VeriFetch AI

Recorded: **2026-12-27 IST** (`2026-12-26T19:24:14Z`)
Environment: Windows 11, Python 3.12.10 (`.venv`), Node.js `v26.13.0`, Git Bash `5.2.37`, Chromium `161.0.8219.4` (Playwright `1.66.1`).

## Summary

| Step | Command | Result | Duration | Notes |
| --- | --- | --- | --- | --- |
| Bootstrap (pass 1) | `powershell -File scripts\bootstrap.ps1` | PASS | ~25s | Created `.env`, verified SQLite & Chromium, doctor `PASS` |
| Bootstrap (pass 2, idempotency) | `powershell -File scripts\bootstrap.ps1` | PASS | ~25s | `idempotent: no changes needed`, preserved `.env`, zero reinstalls |
| Ruff lint | `.venv\Scripts\python.exe -m ruff check app server.py scripts tests eval` | PASS | 0.31s | `All checks passed!` (0 errors) |
| Pytest (offline) | `.venv\Scripts\python.exe -m pytest -m "not live" -v` | PASS | 48.92s | **58 passed**, 0 failed, 0 skipped |
| Local mimic benchmark | `.venv\Scripts\python.exe eval/local_benchmark.py` | PASS | 40.50s | Output in `eval/runs/local_benchmark.json` |
| Official `MODE=check` | `MODE=check PORT=8787 ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" QUERY="IANA HTTP Status Code Registry" bash run-benchmark.sh` | PASS | <10s | Exact line: `Engine smoke check passed.` (`rc=0`, port 8787 freed) |
| Official `MODE=practice` | Not executed | SKIPPED | — | Requires participant identity & user approval |
| Official `MODE=final` | Not executed | SKIPPED | — | Locks 1 official submission; requires explicit user approval |

## Pytest Breakdown (58 collected)
- `tests/heldout/test_heldout_eval.py`: **10 passed**
- `tests/integration/test_e2e_server.py`: **7 passed**
- `tests/unit/test_contract.py`: **19 passed**
- `tests/unit/test_extract_tables_pdf.py`: **4 passed**
- `tests/unit/test_search_rank.py`: **4 passed**
- `tests/unit/test_security_ssrf.py`: **14 passed**

## Issues Found & Fixed During Testing
1. **SSRF IP-literal exception swallowing (`app/retrieval/url_policy.py`)**: `UnsafeURLError` inherited from `ValueError`, so `except ValueError: pass` around `ipaddress.ip_address()` accidentally swallowed `UnsafeURLError` for literal private/loopback/metadata IPs. Fixed by separating parsing from validation; all 9 unsafe URL cases now raise `UnsafeURLError`.
2. **Role ranking subdomain & BM25 weight (`app/search/rank.py`)**: Matching role terms against the hostname (`docs.example.org`) falsely boosted `/pricing` for `engineering`, and role bonuses were too weak to overcome a generic `"plan"` match. Fixed by matching role terms against `path + title + snippet` and increasing role bonus weights.
3. **Year extraction boundary (`app/safety/verify.py`)**: `\b(1[89]\d{2}|20\d{2})\b` missed `FY2024`. Fixed with `(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)`.
4. **PyMuPDF `fitz` deprecation warning**: Switched to `import pymupdf` across extraction, doctor, bootstrap, and fixtures.
5. **Windows temp SQLite teardown**: Set `ignore_cleanup_errors=True` on test `TemporaryDirectory` contexts where Windows briefly retains file locks after process termination.
6. **Lint cleanup**: Fixed 11 auto-fixable Ruff issues (imports, duplicate set entry, unnecessary `encode("utf-8")`).
