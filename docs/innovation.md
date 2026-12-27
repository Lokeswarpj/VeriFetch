# VeriFetch AI — Technical Innovations

VeriFetch AI concentrates engineering depth on the three interconnected core problems prioritized for Hack With Flame 2.0:
1. **Primary Problem 1:** Excessive context consumption (token bloat).
2. **Primary Problem 2:** Unsupported claims and unreliable citations.
3. **Core Enabling Problem 7:** Structural information loss across tables, filings, charts, and PDFs.

---

## 1. Adaptive Hierarchical Evidence Retrieval (AHER) — `app/evidence/aher.py`

Instead of fixed-size token chunking, AHER indexes every document across **12 granularities**:
`document`, `section`, `subsection`, `paragraph`, `sentence`, `table`, `row`, `cell`, `chart`, `caption`, `footnote`, and `code_block`.

Every `EvidenceNode` preserves:
- Deterministic coordinate `node_id` linked to its immutable `slice_id` and `snapshot_id`
- Parent/child tree pointers, `heading_path`, and source `location` (`page`, `row_index`, `col_index`, `section_index`, `char_offset`)
- Extracted `entities`, `dates`, `periods`, `units`, `currency`, and safety/quality `flags` (`negation`, `qualifier`, `restated`, `partial`, `injection_cleaned`)

**Abbreviation-safe sentence splitting** prevents corrupting entities like `"Dr. Helena Markov"`, `"U.S. Supreme Court"`, or `"Beacon v. Northgate"`.

**Hybrid retrieval** combines normalized BM25, char-trigram cosine similarity (lightweight morphological bridge with zero heavy model downloads), exact phrase matching, entity overlap, numeric/period/version matching, heading/table-header overlap, negation alignment, recency tie-breaking, and **intent-adaptive granularity fit** (e.g., `row`/`table` for numerical queries, `sentence`/`paragraph` for claim checks, `table`/`row` for comparisons).

---

## 2. Provenance-Aware Evidence Graph — `app/evidence/graph.py`

Built inside the existing SQLite store (`evidence_nodes` + `evidence_edges` — no separate graph database overhead). Every edge strictly records its `origin`:

- **`structural` (directly extracted from layout/DOM/PDF):** `CONTAINS`, `BELONGS_TO`, `HAS_ROW`, `HAS_COLUMN`, `HAS_UNIT`, `HAS_PERIOD`, `HAS_FOOTNOTE`, `REFERENCES`.
- **`inferred` (deterministic, evidence-backed only — requires non-empty `evidence_note`):**
  - `SUPERSEDES`: emitted only when a node uses an explicit amendment/suspension verb (`supersedes`, `replaces`, `obsoletes`, `amends`, `suspends`, `repeals`) referencing a matching identifier (`190/BC`, `RFC 7231`, `Section 5.3`, etc.).
  - `SUPPORTS` / `CONTRADICTS`: emitted between nodes (including sibling paragraphs in the same section!) sharing entity + numeric content where the deterministic claim verifier confirms agreement or conflict.

---

## 3. Evidence Sufficiency Engine — `app/evidence/sufficiency.py`

Evaluates **10 deterministic completeness checks** against the analyzed `EvidenceIntent`:
1. `entity_present`
2. `metric_present`
3. `numeric_present`
4. `units_and_currency_present`
5. `headers_present`
6. `period_or_version_present`
7. `negation_checked`
8. `qualifiers_preserved`
9. `source_integrity`
10. `context_complete`

When evidence is incomplete, **bounded graph-guided expansion** (`max_hops=3`, `token_budget=1400`, deadline-aware) expands bare cells → parent rows, attaches `HAS_UNIT` / `HAS_FOOTNOTE` / `caption` context, pulls `SUPERSEDES` and `CONTRADICTS` neighbors, expands orphan sentences → parent paragraphs, and adds complementary ranked nodes. If facts genuinely do not exist, it returns an honest `sufficient=False` report with exact `missing` slots.

---

## 4. Minimum Sufficient Evidence Capsules (MSEC) — `app/evidence/capsule.py`

Greedy budget-constrained selection maximizing utility per token cost:

$$U(u \mid S) = 1.0 \cdot \text{rel}(u) + 2.8 \cdot \Delta\text{sufficiency}(S \cup \{u\}) + 1.4 \cdot \text{exact\_match}(u) + 0.9 \cdot \text{context\_gain}(u) - 1.6 \cdot \text{redundancy}(u, S)$$

$$\text{score}(u \mid S) = \frac{U(u \mid S)}{\max(16, \text{tokens}(u))^{0.35}}$$

After greedy selection, graph traversal guarantees that directly attached footnotes, `SUPERSEDES` amendment/suspension nodes, and `CONTRADICTS` counter-evidence nodes are **never dropped merely to shrink tokens**. Capsules are an internal representation serialized strictly through official `agent-search/1` `/inspect` and `/open` responses without undocumented mandatory fields.

---

## 5. Claim-Grounded Verification — `app/safety/verify.py`

Outputs four calibrated outcomes (`supported`, `contradicted`, `insufficient`, `ambiguous`) with exact `matched_span` / `contradicting_span` provenance. Deterministic traps handled:
- **Scale normalization & mismatch:** `$3.8 billion` == `$3,800 million` (`SUPPORTED`), vs `$3.8 million` (`CONTRADICTED`).
- **Metric qualifier mismatch:** `current assets` vs `total assets`, `net` vs `gross`, `operating income` vs `net income`, `short-term` vs `long-term`, `diluted` vs `basic`, `unrestricted` vs `restricted`.
- **Unit traps:** `5 percentage points` vs `5%` (`CONTRADICTED`); `500 bps` == `5 pp` (`SUPPORTED`).
- **Parenthetical negatives & polarity:** `(47.8)` == `-47.8` (`SUPPORTED`), vs `+47.8` (`CONTRADICTED`); loss vs gain polarity.
- **Bound qualifiers:** `"up to 25 ms"` vs exact `"25 ms"` (`AMBIGUOUS`).
- **Fiscal vs calendar year:** `FY2024` vs unlabeled `2024` (`AMBIGUOUS`).
- **Contextual contradiction & ambiguity:** contrast clauses with explicit negation → `CONTRADICTED`; contrast clauses limiting scope → `AMBIGUOUS`.

---

## 6. Structure-Aware Document Intelligence — `app/extract/`

- **HTML tables (`tables.py`):** multi-row headers, `rowspan`/`colspan`, nested-table flattening preserving outer column alignment, ragged/missing cells, `extract_financial_metadata()` (scale, currency, periods, restated markers, parenthetical negative count), targeted `slice_table_rows()` preserving totals/headers/units/footnotes.
- **PDFs (`pdf.py`):** **lazy `pymupdf` import** (cut server cold startup from **3.37 s → 1.92 s**), column-major reading order via x-band clustering, repeated header/footer stripping across pages, rotated page normalization, cross-page split-table stitching (`page_range: "1-2"`), optional Tesseract OCR check without guessing.
- **Charts (`html.py`):** structured SVG `<title>`/`<desc>`/`<text>` extraction into `chart_data` (`labels`, `values`, `units`); honest `partial` warning on unreadable image-only charts.
