"""Innovation 3 — Evidence Sufficiency Engine.

Evaluates 10 deterministic completeness checks against an EvidenceIntent and performs
bounded, graph-guided context expansion when evidence is incomplete. Never fabricates
missing facts — returns an honest insufficient-evidence outcome when verification
remains impossible within budget.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from app.evidence.aher import EvidenceIntent, EvidenceNode, ScoredNode
from app.evidence.graph import EvidenceGraph

_NUM_PRESENT_RE = re.compile(r"\(?-?\$?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?%?|\d+")
_UNIT_PRESENT_RE = re.compile(
    r"\b(in\s+(?:thousands|millions|billions)|thousands|millions|billions|usd|eur|gbp|jpy|cad|"
    r"dollars?|percent|%|percentage\s+points?|pp|bps|mwh|kwh|mv/pa|bytes?|kb|mb|gb|gib|mib|"
    r"weeks?|days?|months?|years?)\b|[$€£¥]",
    re.I,
)
_QUAL_PRESENT_RE = re.compile(
    r"\b(except|excluding|excluded|unless|only|up\s+to|at\s+least|at\s+most|net|gross|"
    r"restated|revised|reclassified|unrestricted|restricted|suspended|amended|footnote|note)\b",
    re.I,
)
_METRIC_STOP = {
    "what", "when", "where", "which", "does", "did", "show", "give", "find", "list",
    "tell", "total", "exact", "report", "annual", "year", "years", "page", "site",
}


@dataclass(frozen=True)
class SufficiencyReport:
    sufficient: bool
    score: float  # 0.0 .. 1.0 over applicable checks
    checks: dict[str, bool | None]  # None = not applicable for this query intent
    missing: list[str]
    expansion_actions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "sufficient": self.sufficient,
            "score": round(self.score, 3),
            "checks": self.checks,
            "missing": self.missing,
            "expansion_actions": self.expansion_actions,
        }


def check_sufficiency(
    nodes: list[EvidenceNode],
    intent: EvidenceIntent,
    *,
    expansion_actions: list[str] | None = None,
) -> SufficiencyReport:
    """Run all 10 deterministic sufficiency checks on a candidate node bundle."""
    if not nodes:
        return SufficiencyReport(
            sufficient=False,
            score=0.0,
            checks={
                "entity_present": False,
                "metric_present": False,
                "numeric_present": False if intent.intent_type == "number" else None,
                "units_and_currency_present": None,
                "headers_present": None,
                "period_or_version_present": False if (intent.years or intent.periods or intent.versions) else None,
                "negation_checked": None,
                "qualifiers_preserved": None,
                "source_integrity": False,
                "context_complete": False,
            },
            missing=["no_evidence_nodes"],
            expansion_actions=list(expansion_actions or []),
        )

    combined_text = "\n".join(n.text for n in nodes)
    combined_lower = combined_text.lower()
    combined_headers = " ".join(n.heading_path for n in nodes).lower()
    hay_all = f"{combined_headers}\n{combined_lower}"

    # 1. Entity present
    entity_present: bool | None = None
    if intent.entities:
        ent_hits = sum(1 for e in intent.entities if e.lower() in hay_all or any(w in hay_all for w in e.lower().split() if len(w) >= 4))
        entity_present = ent_hits >= 1

    # 2. Metric / subject present
    metric_tokens = [t for t in intent.tokens if t not in _METRIC_STOP and not t.isdigit()]
    if metric_tokens:
        m_hits = sum(1 for t in metric_tokens if t in hay_all)
        metric_present: bool | None = m_hits >= min(2, max(1, len(metric_tokens) // 2))
    else:
        metric_present = True

    # 3. Numeric value present (for numeric/comparison queries)
    numeric_present: bool | None = None
    if intent.intent_type == "number" or intent.numbers:
        if intent.numbers:
            cleaned_hay = combined_text.replace(",", "")
            numeric_present = any(n.strip("(),$%") in cleaned_hay for n in intent.numbers)
        else:
            numeric_present = bool(_NUM_PRESENT_RE.search(combined_text))

    # 4. Units & currency present (for numeric/table financial evidence)
    has_table_or_row = any(n.granularity in {"table", "row", "cell", "chart"} for n in nodes)
    units_and_currency_present: bool | None = None
    if has_table_or_row or intent.units:
        has_node_unit = any(bool(n.units or n.currency) for n in nodes)
        has_text_unit = bool(_UNIT_PRESENT_RE.search(combined_text))
        units_and_currency_present = has_node_unit or has_text_unit

    # 5. Row/column headers attached (for row/cell nodes)
    headers_present: bool | None = None
    if any(n.granularity in {"row", "cell"} for n in nodes):
        has_headers = all(
            (n.granularity not in {"row", "cell"})
            or ("|" in n.text or "—" in n.text or ":" in n.text or bool(n.structured_value))
            for n in nodes
        )
        headers_present = has_headers

    # 6. Period / year / version match
    period_or_version_present: bool | None = None
    if intent.years or intent.periods or intent.versions:
        hay_compact = hay_all.replace(" ", "")
        y_ok = not intent.years or any(y in hay_all or any(y in d for n in nodes for d in n.dates) for y in intent.years)
        p_ok = not intent.periods or any(p.lower() in hay_compact or any(p.lower() in np_.lower() for n in nodes for np_ in n.periods) for p in intent.periods)
        v_ok = not intent.versions or any(v in hay_all for v in intent.versions)
        period_or_version_present = y_ok and p_ok and v_ok

    # 7. Negation checked
    negation_checked: bool | None = None
    if intent.wants_negation or any("negation" in n.flags for n in nodes):
        # Checked when we have at least a full sentence/row/paragraph containing the negation cue
        negation_checked = any(n.granularity in {"sentence", "paragraph", "section", "subsection", "row", "table"} for n in nodes)

    # 8. Qualifiers preserved (footnotes / exclusions / restated markers)
    qualifiers_preserved: bool | None = None
    needs_qual = any("qualifier" in n.flags or "restated" in n.flags for n in nodes) or bool(_QUAL_PRESENT_RE.search(combined_text))
    if needs_qual:
        has_fn_or_ctx = any(n.granularity in {"footnote", "paragraph", "section", "subsection", "table"} for n in nodes) or len(combined_text) >= 60
        qualifiers_preserved = has_fn_or_ctx

    # 9. Source integrity (no unreadable partial-only node)
    all_partial = all("partial" in n.flags and len(n.text.strip()) < 40 for n in nodes)
    source_integrity = not all_partial

    # 10. Context complete (not a bare orphan fragment)
    total_toks = sum(n.tokens for n in nodes)
    has_only_cell = all(n.granularity == "cell" for n in nodes)
    context_complete = (not has_only_cell) and (total_toks >= 4 or bool(combined_text.strip()))

    checks: dict[str, bool | None] = {
        "entity_present": entity_present,
        "metric_present": metric_present,
        "numeric_present": numeric_present,
        "units_and_currency_present": units_and_currency_present,
        "headers_present": headers_present,
        "period_or_version_present": period_or_version_present,
        "negation_checked": negation_checked,
        "qualifiers_preserved": qualifiers_preserved,
        "source_integrity": source_integrity,
        "context_complete": context_complete,
    }

    applicable = [(k, v) for k, v in checks.items() if v is not None]
    passed = sum(1 for _, v in applicable if v is True)
    missing = [k for k, v in applicable if v is False]
    score = passed / max(1, len(applicable))

    # Critical checks that MUST hold for sufficiency
    critical_missing = [m for m in missing if m in {"entity_present", "metric_present", "numeric_present", "period_or_version_present", "source_integrity", "context_complete"}]
    sufficient = (not critical_missing) and score >= 0.8

    return SufficiencyReport(
        sufficient=sufficient,
        score=round(score, 3),
        checks=checks,
        missing=missing,
        expansion_actions=list(expansion_actions or []),
    )


def expand_until_sufficient(
    initial_nodes: list[EvidenceNode],
    ranked_pool: list[ScoredNode],
    graph: EvidenceGraph,
    intent: EvidenceIntent,
    *,
    token_budget: int = 1400,
    max_hops: int = 3,
    deadline_at: float | None = None,
) -> tuple[list[EvidenceNode], SufficiencyReport]:
    """Deterministically expand a candidate node set over the Evidence Graph until sufficient or bounded."""
    selected: list[EvidenceNode] = list(initial_nodes)
    seen_ids: set[str] = {n.node_id for n in selected}
    used_tokens = sum(n.tokens for n in selected)
    actions: list[str] = []

    def _try_add(node: EvidenceNode, reason: str) -> bool:
        nonlocal used_tokens
        if node.node_id in seen_ids:
            return False
        if node.granularity == "document":
            return False
        if used_tokens + node.tokens > token_budget and selected:
            return False
        selected.append(node)
        seen_ids.add(node.node_id)
        used_tokens += node.tokens
        actions.append(reason)
        return True

    report = check_sufficiency(selected, intent, expansion_actions=actions)
    if report.sufficient:
        return selected, report

    for hop in range(max_hops):
        if deadline_at is not None and time.monotonic() >= deadline_at - 0.5:
            actions.append(f"hop_{hop + 1}: stopped (deadline approaching)")
            break
        added_any = False

        # 1. If bare cell/row lacks headers, units, periods or footnotes -> traverse graph table context!
        if any(m in report.missing for m in ("units_and_currency_present", "headers_present", "context_complete", "qualifiers_preserved")):
            for n in list(selected):
                if n.granularity == "cell" and n.parent_id and n.parent_id in graph.nodes:
                    if _try_add(graph.nodes[n.parent_id], f"hop_{hop + 1}: expanded cell -> parent row for column/row labels"):
                        added_any = True
                if n.granularity in {"row", "cell"}:
                    for ctx in graph.table_context_for_row(n.node_id):
                        if _try_add(ctx, f"hop_{hop + 1}: attached table {ctx.granularity} for units/footnotes"):
                            added_any = True
                for fn in graph.footnotes_for(n.node_id):
                    if _try_add(fn, f"hop_{hop + 1}: attached referenced footnote"):
                        added_any = True

        # 2. Traverse SUPERSEDES / amendment / suspension chain for temporal/versioned accuracy
        for n in list(selected):
            for sup in graph.superseding_chain(n.node_id):
                if _try_add(sup, f"hop_{hop + 1}: attached SUPERSEDES amendment/suspension node"):
                    added_any = True

        # 3. Expand orphan sentence -> adjacent sibling sentence or parent paragraph (preserves qualifiers!)
        if any(m in report.missing for m in ("qualifiers_preserved", "context_complete", "negation_checked", "period_or_version_present")):
            for n in list(selected):
                if n.granularity == "sentence" and n.parent_id and n.parent_id in graph.nodes:
                    parent = graph.nodes[n.parent_id]
                    if parent.tokens <= 380:
                        if _try_add(parent, f"hop_{hop + 1}: expanded sentence -> parent paragraph for qualifiers"):
                            added_any = True

        # 4. Pull next highest-ranked complementary node (e.g. missing year/entity/metric)
        if any(m in report.missing for m in ("entity_present", "metric_present", "numeric_present", "period_or_version_present")):
            for sn in ranked_pool:
                if sn.node.node_id in seen_ids:
                    continue
                if sn.score <= 0.5:
                    break
                if _try_add(sn.node, f"hop_{hop + 1}: added complementary {sn.node.granularity} node (score={sn.score:.2f})"):
                    added_any = True
                    break

        report = check_sufficiency(selected, intent, expansion_actions=actions)
        if report.sufficient or not added_any:
            break

    return selected, report
