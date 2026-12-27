# Failure Analysis Matrix & Per-Run Scorecard — VeriFetch AI

> **Privacy note:** Private benchmark resume handles and result URLs are intentionally excluded from this repository document. Only aggregated run metrics, task IDs, failure reasons, and root-cause diagnoses from `data/verifetch.db` and official grader task summaries are recorded.

## 1. Per-Run Scorecard (Official `MODE=practice`)

| Run | Solved / Total | Median Tokens | `missing_fact` | `wrong_order` | `wrong_value` | `too_much_text` | `no_reply` | Other | B1 (15) | B2 (9) | B3 (2) | B4 (1) | B5 (6) | B6 (1) | B7 (8) | B9 (4) | B10 (9) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Run #1 | **4 / 55** | 2,440 | 45 | 1 | 2 | 0 | 0 | 3 (`wrong_source`, `planted_text`, `missed_warning`) | 1 | 0 | 1 | 0 | 0 | 0 | 2 | 0 | 0 |
| Run #2 | **8 / 55** | 2,742 | 44 | 2 | 0 | 1 | 0 | 0 | 1 | 1 | 2 | 1 | 1 | 0 | 2 | 0 | 0 |
| Run #3 | **13 / 55** | 3,342 | 39 | 2 | 1 | 0 | 0 | 0 | 4 | 1 | 2 | 1 | 1 | 0 | 4 | 0 | 0 |
| Run #4 | *4 / 55 (aborted)* | — | — | — | — | — | 45 | Interrupted by server restart | — | — | — | — | — | — | — | — | — |
| **Run #5** | **16 / 55** | **4,041** | **33** | **3** | **1** | **1** | **1** | **0** | **7** | **0** | **2** | **1** | **1** | **0** | **5** | **0** | **0** |
| **Run #6** *(first AHER+Graph+MSEC)* | **13 / 55** | **2,669** *(−34.0%)* | **35** | **2** | **0** | **4** | **1** | **0** | **5** | **0** | **2** | **1** | **1** | **0** | **4** | **0** | **0** |
| **Run #7** *(non-truncating AHER + traces)* | **16 / 55** | **4,251** | **31** | **4** | **0** | **0** | **4** | **0** | **7** | **2** | **1** | **1** | **1** | **0** | **4** | **0** | **0** |
| **Run #8** *(offload + `outline[0]` fixes)* | **17 / 55** | **3,226** *(−20.2% vs R5)* | **34** | **3** | **0** | **1** | **0** | **0** | **7** | **0** | **2** | **1** | **1** | **1** | **5** | **0** | **0** |

### Reconciliation of the 3 "Unaccounted" Cases
- The Run #5 prompt cited **13 passing** + **39 failing** (`missing_fact: 33, wrong_order: 3, wrong_value: 1, too_much_text: 1, no_reply: 1`), leaving 3 unaccounted.
- Official API verification confirmed **Run #3 was 13/55** and **Run #5 was 16/55** (`16 + 39 = 55`).
- Delta from Run #3 → Run #5: gained `+4` (`A1-07`, `A1-12`, `A1-17`, `A7-11`), lost `-1` (`A2-18`, transient `no_reply`). Net: **`+3` (13 → 16)**.

### Run #5 → Run #6 Diff (Why Tokens Dropped 34% but 3 Cases Regressed)
- **Gained:** `0`
- **Regressed (3):** `A1-08` (`missing_fact`), `A1-25` (`missing_fact`), `A7-16` (`missing_fact`)
- **Shifted to `too_much_text` (agent found the fact, exceeded token budget):** `A1-19`, `A1-20`, `A1-21`, `A7-13` (`too_much_text: 1 → 4`)
- **Confirmed root causes of Run #6 regressions (from `data/verifetch.db` + code audit):**
  1. **AHER truncation (`app/evidence/aher.py`):** `_MAX_TOTAL_NODES = 650` stopped building nodes after ~15–20 blocks, silently dropping late sections/tables on long documents (RFC 9110/9111/9113, IANA Character Sets, 10-Ks, Supreme Court opinions, US Census).
  2. **Multi-part slice mismatch (`app/evidence/aher.py`):** `_match_slice_id_for_block()` matched only `block.content[:120]`, mapping all children of multi-part sections `(part 1..N)` to `part 1`'s `slice_id`.
  3. **Unconditional capsule promotion (`app/harness.py`):** `handle_inspect()` promoted `capsule.primary_slice_id` to rank `#1` even when `capsule.sufficiency.sufficient` was `False` or the slice was a tiny banner/nav slice (`PostgreSQL 18 Released!`, `Go Release History` intro, `RFC 9110` early slice).

---

## 2. Failure-Analysis Matrix (12 Failure Origins)

Failure origin taxonomy:
`(1)` Discovery · `(2)` Ranking · `(3)` Retrieval · `(4)` Parsing · `(5)` Indexing · `(6)` Slice selection · `(7)` Compression · `(8)` Context insufficiency · `(9)` Temporal reasoning · `(10)` Multi-hop discovery · `(11)` Numerical extraction · `(12)` Contract/timeout.

| Task ID(s) | Blocker | Run #5 | Run #6 | Primary Origin(s) | Evidence / Diagnosis |
| --- | --- | --- | --- | --- | --- |
| `A1-07, A1-11, A1-12, A1-16, A1-17, A7-06, A7-11, A7-12, A7-15` | B1/B7 | PASS | PASS | — | Verified SEC 10-K (`R*.htm`) & IANA strengths; protected by regression suite. |
| `B3-1, B3-5, B4-1, H-FV-01` | B3/B4/B5 | PASS | PASS | — | Verified injection quarantine, HTTP 200 login shell auth, and temporal amendment chain. |
| `A1-08` (Costco FY21 total assets) | B1 | PASS | `missing_fact` | `(5) Indexing`, `(6) Slice selection` | Run #6 AHER truncation & unconditional capsule promotion displaced balance sheet slice. |
| `A7-08` (Starbucks FY23 inventories/current assets) | B7 | `missing_fact` | `missing_fact` | `(2) Ranking`, `(5) Indexing` | `/find` live probe ranked `Wikipedia: Lam Research` (#1, 0.85) above `STARBUCKS CORP FY2023 10-K R7.htm` (#2, 0.71). |
| `A1-18` (Saskatchewan 2016 census) | B1 | `wrong_value` | `missing_fact` | `(6) Slice selection`, `(11) Numerical` | `Population (Table)` slice `[9]` contains exact row (`64,971 | 6.3%`), but `Infobox` ranked `#1` and `format_outline_title` showed Rank column `1, 2, 3, 4` instead of province names. |
| `A1-19` (Michigan 2010 US census) | B1 | `missing_fact` | `too_much_text` | `(6) Slice selection`, `(7) Compression` | Exact table slice `[22]` is `957 tok` (55+ rows unchunked); `Infobox` ranked `#1`, `Reapportionment` `#2`, table `#5`. |
| `A1-20, A1-21, A7-13` (Barcelona 1992, Sydney 2000, Athens 2004 medals) | B1/B7 | `too_much_text`/`missing_fact` | `too_much_text` | `(6) Slice selection`, `(7) Compression` | Full medal table rows 1–60 are `~809 tok` atomic; `Infobox` ranked `#1` despite lacking country rows; `format_outline_title` printed numeric Rank `1, 2, 3, 4` instead of `France`, `Ukraine`, `Japan`, `Spain`. |
| `A1-22, A1-23` (Croatia 2018 / Morocco 2022 World Cup goals) | B1 | `missing_fact` | `missing_fact` | `(5) Indexing`, `(6) Slice selection` | Tables use headers `GF`/`GA` (not "goals scored"/"goals conceded"); match reports & lead outranked summary stats table. |
| `A1-24, A1-25, A1-26` (RFC 9110/9111/9113) | B1 | `missing_fact`/`PASS`/`missing_fact` | `missing_fact` (A1-26 tok=48) | `(5) Indexing`, `(6) Slice selection` | `_MAX_TOTAL_NODES = 650` cut off sections past block ~20 on 93–472-slice RFCs; capsule promoted early irrelevant slice (`s021`/`s029`). |
| `A2-05` (*Rafiyev v. Mukasey*) | B2 | `missing_fact` | `missing_fact` | `(1) Discovery` | Zero-key legal discovery gap: no Wikipedia article; CourtListener v3/v4 (401/403), Justia (403), LOC (403 Cloudflare challenge). OpenAlex returns HTTP 200 law-review articles without the F.3d cite. |
| `A2-08, A2-10, A2-13, A2-14, A2-15` (Phillips, Brown, Gideon, Miranda, Barnette) | B2 | `missing_fact` | `missing_fact` | `(5) Indexing`, `(6) Slice selection`, `(8) Context insufficiency` | Full primary opinions retrieved from `static.case.law` / `law.cornell.edu`, but rendered as flat `Majority Opinion (part 1..192)` blobs; AHER truncated after ~20 blocks and lost key holding/dissent distinctions. |
| `A2-16` (PEP 585 generics annotations vs runtime) | B2 | `missing_fact` | `missing_fact` | `(6) Slice selection`, `(8) Context insufficiency` | Correct `peps.python.org/pep-0585` retrieved, but section `Parameters to generics are available at runtime` ranked `#5` behind Abstract & Implementation. |
| `A2-17` (PEP 594 stdlib retirement) | B2 | `missing_fact` | `missing_fact` | `(1) Discovery`, `(2) Ranking` | Live `/find` probe ranked PEP 3144, PEP 784, PEP 687 instead of **PEP 594** due to flat non-IDF token weighting in `_search_python_peps`. |
| `A2-18` (PEP 695 type-alias runtime) | B2 | `no_reply` | `no_reply` | `(1) Discovery`, `(12) Timeout/contract` | Live `/find` probe ranked PEP 679 (`assert`) and PEP 696 instead of **PEP 695**; also `no_reply` indicates request timeout/drop needing strict handler deadline guards. |
| `A5-07` (ACL newest accepted papers) | B5 | `missing_fact` | `missing_fact` | `(2) Ranking`, `(7) Compression` | `aclanthology.org/venues/acl` has the exact 2026 count in **211 tokens**, but `/volumes/2026.acl-long` (**462,173 tokens, 1,943 slices**) was also emitted and burned 15,509 reply tokens. |
| `A5-09` (Django two newest LTS) | B5 | `wrong_order` | `wrong_order` | `(1) Discovery`, `(9) Temporal` | Bug in `providers.py`: substring `"go" in "django"` matched `go.dev/doc/devel/release` inside Django queries! |
| `A5-12` (Go two newest feature series) | B5 | `wrong_order` | `missing_fact` | `(2) Ranking`, `(9) Temporal` | Live `/find` ranked `Wikipedia: Android version history` (#1) and `Apple Watch` (#2) above `endoflife.date/api/go.json` (#3) and `go.dev/doc/devel/release` (#4). |
| `A5-13, A5-14` (Ruby 3.x / SQLite 3.x newest) | B5 | `missing_fact` | `missing_fact` | `(6) Slice selection`, `(9) Temporal` | `ruby-lang.org/en/downloads/releases` lists 257 releases unsorted by series; `sqlite.org/changes.html` has 213 slices; lacks continuous semver/ISO-date ordering favoring `.0` initial series releases. |
| `A7-14` (PostgreSQL 18 numeric types) | B7 | `missing_fact` | `missing_fact` | `(6) Slice selection` | Exact Table 8.2 is slice `[2]` (`242 tok`), but Run #6 capsule promoted banner slice `[0]` (`53 tok`, "PostgreSQL 19 Released!"). |
| `A7-16` (IANA character-set MIBenum) | B7 | PASS | `missing_fact` | `(5) Indexing`, `(6) Slice selection` | Run #6 AHER truncation displaced UTF-16/UTF-32 table chunks on 11k-token registry page. |
| `B6-1` (Marta Builds measured job queue) | B6 | `missing_fact` | `missing_fact` | `(4) Parsing` | Page links directly to `[Raw results (CSV)](.../data/queues.csv)`; `harness.py` did not parse `text/csv` into a structured Markdown table. |
| `B9-1` (Mobile kitchen, 3 roles) | B9 | `wrong_order` | `wrong_order` | `(2) Ranking` | Role boost was too weak (+1.0/hit, cap 4.5) and lacked cross-role demotion when a page targets a different role. |
| `B9-2, B9-5, B9-6` (Cloudflare Workers, AWS Lambda, Cloud Run roles) | B9 | `missing_fact` | `missing_fact` | `(2) Ranking`, `(6) Slice selection` | Cloudflare `/runtime-apis/nodejs/http/` outranked core hubs (`/platform/limits/`, `/platform/pricing/`, `/reference/security-model/`); AWS/GCP engineering/security pages not strongly separated. |
| `H-MH-02, 04, 07, 08, 09, 10, 11, 12, 13` (9 Multi-hop Wikipedia tasks) | B10 | `missing_fact` | `missing_fact` | `(4) Parsing`, `(10) Multi-hop discovery`, `(2) Ranking` | Wikipedia pages emitted a noisy `6–176 languages` slice at pos 0 and **stripped internal Wikipedia bridge links** (e.g., `Simon Fraser`, `Subrahmanyan Chandrasekhar`, `Gustave Eiffel`, `Howard Florey`); discovery also fetched noisy `List_of_*`/`Timeline_of_*`/year pages. |

---

## 3. Instrumentation Added
- Created `app/trace.py` (`RequestTracer`, enabled via `TRACE_REQUESTS=1` in environment, writes git-ignored `data/traces.jsonl`).
- Strictly excludes `account`, `password`, `cookie`, `cookies`, `authorization`, `headers`, `token`, `bearer`, `api_key`, `resume`, and `handle`.
- Captures endpoint, latency, query, role, url, top returned URLs/slice_ids/titles/tokens, warning codes, error codes, and capsule sufficiency status for Run #7+ diagnosis.
