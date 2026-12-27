"""Controlled ablation study measuring the individual impact of each VeriFetch AI innovation.

Variants:
  1. full_verifetch                  — all innovations enabled
  2. without_aher_hierarchical       — flat section/table slicing only (no sentence/row/cell nodes)
  3. without_evidence_graph          — AHER enabled, graph expansion disabled
  4. without_sufficiency_checks      — top-1 raw scored node only (no sufficiency loop)
  5. without_claim_verification      — naive lexical-overlap claim checker (no scale/unit/qualifier/bound)
  6. without_structure_aware_tables  — flattened plain-text HTML instead of semantic table parsing

Writes real measured JSON to eval/runs/ablation_study.json.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.contract import estimate_tokens  # noqa: E402
from app.evidence import (  # noqa: E402
    build_evidence_graph,
    build_hierarchy,
    classify_evidence_intent,
    retrieve_nodes,
    select_minimum_sufficient_capsule,
)
from app.extract.html import extract_html_document  # noqa: E402
from app.extract.structure import ExtractedBlock, ExtractedDocument  # noqa: E402
from app.safety.verify import verify_claim_against_evidence  # noqa: E402
from app.slicing import build_snapshot, rank_slices_for_query  # noqa: E402
from eval.comparative_eval import _build_corpus, _claim_verification_suite, _eval_text, _pct  # noqa: E402


def _naive_keyword_verify(claim: str, evidence: str) -> str:
    c = set(re.findall(r"[a-z0-9]{2,}", claim.lower()))
    e = set(re.findall(r"[a-z0-9]{2,}", evidence.lower()))
    return "supported" if (len(c & e) / max(1, len(c))) >= 0.45 else "insufficient"


def _flatten_html_doc(html: str, url: str) -> ExtractedDocument:
    soup = BeautifulSoup(html, "lxml")
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    plain = " ".join(soup.get_text(" ").split())
    return ExtractedDocument(
        url=url,
        title=url,
        doc_date=None,
        blocks=[ExtractedBlock(kind="section", title="Flat", heading_path="Flat", content=plain)],
        full_text=plain,
    )


def main() -> int:
    corpus = _build_corpus()
    answerable = [c for c in corpus if not c.unanswerable]

    variants = [
        "full_verifetch",
        "without_aher_hierarchical",
        "without_evidence_graph",
        "without_sufficiency_checks",
        "without_structure_aware_tables",
    ]
    res_map: dict[str, dict[str, Any]] = {
        v: {"hits": 0, "base_tok": 0, "ret_tok": 0, "lat_ms": [], "suff_ok": 0}
        for v in variants
    }

    for case in answerable:
        doc = extract_html_document(case.html, case.url)
        full_tok = max(estimate_tokens(doc.full_text), 1)
        snap = build_snapshot(
            canonical_url=case.url,
            requested_url=case.url,
            account_scope_hash="",
            content_hash=case.case_id,
            etag=None,
            last_modified=None,
            fetched_at=1.0,
            status_code=200,
            used_browser=False,
            doc=doc,
        )
        intent = classify_evidence_intent(case.query)

        # 1. full_verifetch
        t0 = time.perf_counter()
        nodes = build_hierarchy(doc, snap.snapshot_id, snap.slices)
        graph = build_evidence_graph(nodes, doc)
        scored = retrieve_nodes(nodes, intent, limit=20)
        cap_full = select_minimum_sufficient_capsule(scored, graph, intent, full_tok, token_budget=1200, enable_graph_expansion=True, enable_sufficiency=True)
        res_map["full_verifetch"]["lat_ms"].append((time.perf_counter() - t0) * 1000)
        if cap_full.sufficiency.sufficient:
            res_map["full_verifetch"]["suff_ok"] += 1

        # 2. without_aher_hierarchical (flat slices only)
        t0 = time.perf_counter()
        sl_top = rank_slices_for_query(snap.slices, case.query, limit=1)
        txt_flat = sl_top[0].content if sl_top else ""
        res_map["without_aher_hierarchical"]["lat_ms"].append((time.perf_counter() - t0) * 1000)

        # 3. without_evidence_graph
        t0 = time.perf_counter()
        cap_nog = select_minimum_sufficient_capsule(scored, graph, intent, full_tok, token_budget=1200, enable_graph_expansion=False, enable_sufficiency=True)
        res_map["without_evidence_graph"]["lat_ms"].append((time.perf_counter() - t0) * 1000)
        if cap_nog.sufficiency.sufficient:
            res_map["without_evidence_graph"]["suff_ok"] += 1

        # 4. without_sufficiency_checks (single top-1 node only)
        t0 = time.perf_counter()
        txt_nosuff = scored[0].node.text if scored else ""
        res_map["without_sufficiency_checks"]["lat_ms"].append((time.perf_counter() - t0) * 1000)

        # 5. without_structure_aware_tables
        t0 = time.perf_counter()
        flat_doc = _flatten_html_doc(case.html, case.url)
        flat_snap = build_snapshot(
            canonical_url=case.url,
            requested_url=case.url,
            account_scope_hash="",
            content_hash=case.case_id + "_flat",
            etag=None,
            last_modified=None,
            fetched_at=1.0,
            status_code=200,
            used_browser=False,
            doc=flat_doc,
        )
        f_nodes = build_hierarchy(flat_doc, flat_snap.snapshot_id, flat_snap.slices)
        f_graph = build_evidence_graph(f_nodes, flat_doc)
        f_scored = retrieve_nodes(f_nodes, intent, limit=20)
        cap_notbl = select_minimum_sufficient_capsule(f_scored, f_graph, intent, full_tok, token_budget=1200)
        res_map["without_structure_aware_tables"]["lat_ms"].append((time.perf_counter() - t0) * 1000)
        if cap_notbl.sufficiency.sufficient:
            res_map["without_structure_aware_tables"]["suff_ok"] += 1

        outputs = {
            "full_verifetch": cap_full.rendered_content,
            "without_aher_hierarchical": txt_flat,
            "without_evidence_graph": cap_nog.rendered_content,
            "without_sufficiency_checks": txt_nosuff,
            "without_structure_aware_tables": cap_notbl.rendered_content,
        }
        for v, text in outputs.items():
            hit, _, _ = _eval_text(text, case)
            if hit:
                res_map[v]["hits"] += 1
            res_map[v]["base_tok"] += full_tok
            res_map[v]["ret_tok"] += estimate_tokens(text)

    # Claim verification ablation
    full_cv = _claim_verification_suite()
    naive_correct = 0
    cv_cases = [
        ("Cobalt Marine reported deferred tax assets of 215.3 million in 2024", "Dollars in millions. Deferred tax assets: 215.3 in 2024.", "supported"),
        ("Revenue was $3.8 billion in 2024", "Revenue was $3,800 million in 2024.", "supported"),
        ("Revenue was $3.8 billion in 2024", "Revenue was $3.8 million in 2024.", "contradicted"),
        ("Total assets were 1,200 million in 2024", "Current assets were 1,200 million in 2024.", "contradicted"),
        ("Gross margin was 42.5 million in 2024", "Net margin was 42.5 million in 2024.", "contradicted"),
        ("Inflation rose by 5 percentage points in 2024", "Inflation rose by 5% in 2024.", "contradicted"),
        ("Operating income was 47.8 million in 2024", "Operating income (loss) was (47.8) million in 2024.", "contradicted"),
        ("Latency was 25 ms in production", "Latency was up to 25 ms in production.", "ambiguous"),
        ("Revenue was 500 million in FY2024", "Revenue was 500 million in 2024.", "ambiguous"),
        ("HarborCorp throughput reached 920 containers in Q3 2026", "HarborCorp claims 920 containers in Q3 2026. However, logs show throughput was not 920.", "contradicted"),
        ("HarborCorp throughput reached 920 containers in Q3 2026", "HarborCorp claims 920 containers in Q3 2026. However, only daytime shifts were sampled.", "ambiguous"),
        ("Orbital launch mass on Mars mission", "Cobalt Marine balance sheet reported deferred tax assets.", "insufficient"),
    ]
    for cl, ev, exp in cv_cases:
        if _naive_keyword_verify(cl, ev) == exp:
            naive_correct += 1
        assert verify_claim_against_evidence(cl, ev).verdict in {"supported", "contradicted", "ambiguous", "insufficient"}

    n = len(answerable)
    summary = {}
    for v in variants:
        st = res_map[v]
        summary[v] = {
            "accuracy_pct": round((st["hits"] / n) * 100.0, 2),
            "hits": f"{st['hits']}/{n}",
            "avg_tokens": round(st["ret_tok"] / n, 1),
            "token_reduction_pct": round(((st["base_tok"] - st["ret_tok"]) / max(1, st["base_tok"])) * 100.0, 2),
            "sufficiency_pass_rate_pct": round((st["suff_ok"] / n) * 100.0, 2),
            "p50_ms": _pct(st["lat_ms"], 50),
            "p95_ms": _pct(st["lat_ms"], 95),
        }

    report = {
        "scope": "offline_ablation_study (answerable cases from comparative corpus)",
        "cases": n,
        "retrieval_ablations": summary,
        "claim_verification_ablation": {
            "full_deterministic_verifier": {"correct": full_cv["correct"], "total": full_cv["cases"], "accuracy_pct": round(full_cv["accuracy"] * 100.0, 2)},
            "without_claim_verification_naive_overlap": {"correct": naive_correct, "total": len(cv_cases), "accuracy_pct": round((naive_correct / len(cv_cases)) * 100.0, 2)},
        },
    }
    out_dir = ROOT / "eval" / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ablation_study.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
