# Submission Checklist — Hack the Flame 2.0

Reference: https://hack.produck.dev/flame/benchmark (verified 2026-12-27)

## 1. Live Benchmark Run (`MODE=final`)
> **Note:** A scored benchmark run is **not** the Flame project hand-in. `MODE=final` locks **one** non-void official submission per team name + IP.

- [x] Official `agent-search/1` HTTP contract implemented strictly (`/find`, `/inspect`, `/open`).
- [x] Unmodified `run-benchmark.sh` present (SHA-256: `5BF5F8FD7E2EDB127A944A6E6DB51AFA4CF689E4E47990A61598F1708CEA298C`).
- [x] Local `MODE=check` passes (`Engine smoke check passed.`).
- [x] Offline unit, adversarial, integration, held-out suites pass.
- [ ] Optional: Set `SEARCH_API_KEY` (Brave/Tavily/Serper/Exa) in `.env` if you want broader live web recall beyond zero-key public providers during practice/final.
- [ ] Confirm `NAME`, `TEAM_NAME`, `EMAIL` (and team pass if required by organizers).
- [ ] Run `MODE=practice` (up to 50 non-void runs shared by team+IP) and inspect feedback.
- [ ] **Only after explicit team approval**, run `MODE=final` once during the finals window (opened Dec 26 at 12:30 UTC / 18:00 IST).

Exact commands (PowerShell/Git Bash):
```bash
# Practice (do not commit credentials or resume handles)
MODE=practice NAME="Your Name" TEAM_NAME="Your Team" EMAIL="you@example.org" \
  ENGINE_NAME="VeriFetch AI" ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  PORT=8787 bash run-benchmark.sh

# Final (ONLY with explicit approval — locks 1 official submission)
MODE=final NAME="Your Name" TEAM_NAME="Your Team" EMAIL="you@example.org" \
  ENGINE_NAME="VeriFetch AI" ENGINE_CMD=".venv/Scripts/python.exe server.py --port 8787" \
  PORT=8787 bash run-benchmark.sh
```

## 2. Flame Project Hand-In (Separate Deliverable)
- [ ] **Public GitHub repository**: Intended remote `https://github.com/Lokeswarpj/VeriFetch.git` — review `git status` & `git diff`, confirm `.env` / DBs / secrets are ignored, **push only after user approval**.
- [ ] **Demo video (<= 3 minutes)** — draft script below; record genuinely from live terminal/API output.
- [ ] **Short write-up** — draft below explaining the engine and actual use of Produck.
- [ ] **Hand-in destination**: Marked *"pending confirmation"* on official guide as of 2026-12-27 — confirm destination with organizers.
- [ ] Deployed URL (optional; not required).

## 3. Demo Video Script (<= 3:00)
1. **0:00–0:25 — Problem**: Agents waste 40k+ tokens on full-page dumps, cite unsupported claims, obey hidden prompt injections, and break on HTTP 200 login shells & tables.
2. **0:25–0:55 — Architecture**: Show `server.py` startup (<3s) and explain `agent-search/1` (`POST /find` → `POST /inspect` → `POST /open`), immutable SQLite snapshots, SSRF defense, and two-stage prompt-injection quarantine.
3. **0:55–1:40 — Live Demo (`/find` → `/inspect` → `/open`)**: Run the live `IANA HTTP Status Code Registry` query showing `trust: 0.99`, `outline` returning a compact 254-token Markdown table slice (instead of the whole registry), and `/open` reproducing exact `421`/`422`/`425` rows & RFC references.
4. **1:40–2:15 — Safety & Access Demo**: Show `/inspect` on the mixed-injection fixture returning `warnings: [{"code":"injection",...}]` while preserving the real deadline (`2027-01-19`) and quoted research example, and the HTTP 200 login-shell warning vs normal page with "Sign in" link.
5. **2:15–2:45 — Benchmark & Smoke Check**: Show `eval/runs/local_benchmark.json` metrics (98.25% long-page token reduction, 3.81x HTTP-first vs always-browser speedup, 10/10 exact-match on synthetic fixtures) and `bash run-benchmark.sh` printing `Engine smoke check passed.`.
6. **2:45–3:00 — Close & Limitations**: Honest note on zero-key TLS/provider variance, scanned OCR fallback, and link to GitHub repo.

## 4. Short Write-Up Draft (Project Hand-In)
> **VeriFetch AI** is a local HTTP search engine built for Produck's Hack the Flame 2.0 `agent-search/1` benchmark contract. Rather than returning whole-page dumps or chatbot summaries, it separates discovery (`POST /find`), query-aware structural inspection (`POST /inspect`), and immutable evidence extraction (`POST /open`).
>
> Key capabilities include: request-scoped `source.search_url` discovery (HTML form, JSON API, and Playwright JS fallback) plus concurrent public/API web search; role-aware and freshness/period-aware ranking with spam/duplicate penalties; semantic HTML table (`rowspan`/`colspan`, units, negatives, footnotes), SVG/image chart, and PyMuPDF PDF extraction; HTTP-first retrieval with SSRF-safe DNS/redirect validation, scoped `account` session isolation, and HTTP 200 login-shell detection; and a two-stage prompt-injection detector that quarantines hidden/live overrides while preserving real deadlines and quoted research examples.
>
> **How we used Produck**: We integrated the Produck plugin and MCP tooling inside Antigravity to draw the Hack the Flame 2.0 theme, align strictly with Produck's published `agent-search/1` contract (`https://hack.produck.dev/flame/benchmark`), and validate our local engine directly against Produck's unmodified `run-benchmark.sh` runner (`MODE=check` passed).
