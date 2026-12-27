"""Innovation 4 — Minimum Sufficient Evidence Capsules (MSEC).

Implements a documented budget-constrained greedy selection algorithm maximizing
evidence utility per token^alpha while guaranteeing required headers, units,
footnotes, and qualifiers are never dropped merely to hit a compression ratio.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from app.contract import estimate_tokens
from app.evidence.aher import EvidenceIntent, EvidenceNode, ScoredNode
from app.evidence.graph import EvidenceGraph
from app.evidence.sufficiency import SufficiencyReport, check_sufficiency, expand_until_sufficient

# Utility weights (documented for reproducibility & ablation)
W_RELEVANCE = 1.0
W_SUFFICIENCY_GAIN = 2.8
W_EXACT_MATCH = 1.4
W_CONTEXT_GAIN = 0.9
W_REDUNDANCY = 1.6
TOKEN_LENGTH_EXPONENT = 0.35


@dataclass
class EvidenceCapsule:
    capsule_id: str
    intent_type: str
    primary_slice_id: str | None
    selected_nodes: list[EvidenceNode]
    rendered_content: str
    tokens: int
    baseline_tokens: int
    compression_ratio: float  # (baseline - tokens) / baseline in 0..1
    sufficiency: SufficiencyReport
    provenance: list[dict[str, Any]] = field(default_factory=list)
    graph_edges_used: list[dict[str, Any]] = field(default_factory=list)
    expansion_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "capsule_id": self.capsule_id,
            "intent_type": self.intent_type,
            "primary_slice_id": self.primary_slice_id,
            "selected_node_ids": [n.node_id for n in self.selected_nodes],
            "selected_nodes": [
                {
                    "node_id": n.node_id,
                    "granularity": n.granularity,
                    "heading_path": n.heading_path,
                    "tokens": n.tokens,
                    "text": n.text,
                    "location": n.location,
                    "units": n.units,
                    "currency": n.currency,
                    "flags": n.flags,
                }
                for n in self.selected_nodes
            ],
            "rendered_content": self.rendered_content,
            "tokens": self.tokens,
            "baseline_tokens": self.baseline_tokens,
            "compression_ratio": round(self.compression_ratio, 4),
            "compression_pct": round(self.compression_ratio * 100.0, 2),
            "sufficiency": self.sufficiency.to_dict(),
            "provenance": self.provenance,
            "graph_edges_used": self.graph_edges_used,
            "expansion_reasons": self.expansion_reasons,
        }


def _token_set(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{2,}", (text or "").lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _node_exact_bonus(node: EvidenceNode, intent: EvidenceIntent) -> float:
    hay = node.text.lower()
    bonus = 0.0
    if any(p in hay for p in intent.phrases):
        bonus += 0.6
    if any(n.strip("(),$%") in hay.replace(",", "") for n in intent.numbers if n):
        bonus += 0.5
    if any(y in hay for y in intent.years):
        bonus += 0.4
    return min(1.0, bonus)


def _render_capsule_content(nodes: list[EvidenceNode]) -> str:
    """Render exact source text faithfully without fabricating quotes or paraphrasing."""
    # Deduplicate nodes whose exact text is already fully contained in another selected node
    ordered = sorted(
        nodes,
        key=lambda n: (
            int(n.location.get("section_index", 0)),
            int(n.location.get("paragraph_index", 0)),
            int(n.location.get("row_index", 0)),
            int(n.location.get("sentence_index", 0)),
            n.node_id,
        ),
    )
    # Remove strictly subsumed children when parent is also selected
    kept: list[EvidenceNode] = []
    for n in ordered:
        n_clean = " ".join(n.text.split())
        if not n_clean:
            continue
        if any(
            other.node_id != n.node_id
            and n_clean in " ".join(other.text.split())
            and other.granularity in {"table", "section", "subsection", "paragraph", "row"}
            for other in ordered
        ):
            continue
        kept.append(n)

    parts: list[str] = []
    seen_txt: set[str] = set()
    for n in kept:
        t = n.text.strip()
        if t in seen_txt:
            continue
        seen_txt.add(t)
        parts.append(t)
    return "\n\n".join(parts)


def select_minimum_sufficient_capsule(
    ranked_pool: list[ScoredNode],
    graph: EvidenceGraph,
    intent: EvidenceIntent,
    baseline_tokens: int,
    *,
    token_budget: int = 1200,
    max_nodes: int = 6,
    enable_graph_expansion: bool = True,
    enable_sufficiency: bool = True,
    deadline_at: float | None = None,
) -> EvidenceCapsule:
    """Greedy budget-constrained selection maximizing U(u|S) / max(16, tokens(u))^alpha."""
    if not ranked_pool:
        empty_report = check_sufficiency([], intent)
        return EvidenceCapsule(
            capsule_id=f"cap_{hashlib.sha256(intent.raw.encode('utf-8')).hexdigest()[:10]}",
            intent_type=intent.intent_type,
            primary_slice_id=None,
            selected_nodes=[],
            rendered_content="",
            tokens=0,
            baseline_tokens=baseline_tokens,
            compression_ratio=0.0,
            sufficiency=empty_report,
        )

    # Normalize relevance scores to 0..1
    max_rel = max((sn.score for sn in ranked_pool), default=1.0) or 1.0
    rel_map = {sn.node.node_id: sn.score / max_rel for sn in ranked_pool}

    selected: list[EvidenceNode] = []
    selected_ids: set[str] = set()
    selected_tok_sets: list[set[str]] = []
    used_tokens = 0
    cur_suff = check_sufficiency([], intent)

    candidates = ranked_pool[: min(24, len(ranked_pool))]

    while len(selected) < max_nodes:
        best_sn: ScoredNode | None = None
        best_eff = -1e9

        for sn in candidates:
            n = sn.node
            if n.node_id in selected_ids:
                continue
            if selected and used_tokens + n.tokens > token_budget:
                continue
            # Check redundancy against already selected nodes
            n_tset = _token_set(n.text)
            max_red = max((_jaccard(n_tset, prev) for prev in selected_tok_sets), default=0.0)
            if selected and max_red >= 0.85:
                continue

            trial_suff = check_sufficiency([*selected, n], intent) if enable_sufficiency else cur_suff
            suff_gain = max(0.0, trial_suff.score - cur_suff.score)
            ctx_gain = 0.5 if n.granularity in {"footnote", "caption"} else (0.35 if n.units else 0.0)

            utility = (
                W_RELEVANCE * rel_map.get(n.node_id, 0.0)
                + W_SUFFICIENCY_GAIN * suff_gain
                + W_EXACT_MATCH * _node_exact_bonus(n, intent)
                + W_CONTEXT_GAIN * ctx_gain
                - W_REDUNDANCY * max_red
            )
            eff = utility / (max(16, n.tokens) ** TOKEN_LENGTH_EXPONENT)

            if eff > best_eff:
                best_eff = eff
                best_sn = sn

        if best_sn is None:
            break
        if selected and (not enable_sufficiency or cur_suff.sufficient) and best_eff < 0.08:
            break

        chosen = best_sn.node
        selected.append(chosen)
        selected_ids.add(chosen.node_id)
        selected_tok_sets.append(_token_set(chosen.text))
        used_tokens += chosen.tokens
        cur_suff = check_sufficiency(selected, intent)

        # Stop immediately when sufficiency is reached for non-comparison queries if budget is tight
        if enable_sufficiency and cur_suff.sufficient and not intent.wants_comparison and len(selected) >= 1:
            # Allow adding a direct footnote/unit node via graph expansion below
            break

    # Controlled Evidence Graph context expansion when sufficiency checks fail OR footnotes/contradictions/amendments exist
    if enable_graph_expansion and enable_sufficiency and not cur_suff.sufficient:
        selected, cur_suff = expand_until_sufficient(
            selected,
            ranked_pool,
            graph,
            intent,
            token_budget=token_budget,
            max_hops=3,
            deadline_at=deadline_at,
        )
    elif enable_graph_expansion:
        # Always preserve directly attached footnotes, SUPERSEDES amendments, and CONTRADICTS nodes!
        extra_actions = list(cur_suff.expansion_actions)
        existing = {n.node_id for n in selected}
        for n in list(selected):
            if n.granularity in {"row", "cell"}:
                for ctx in graph.table_context_for_row(n.node_id):
                    if ctx.node_id not in existing and ctx.granularity == "footnote" and (used_tokens + ctx.tokens) <= token_budget + 180:
                        selected.append(ctx)
                        existing.add(ctx.node_id)
                        used_tokens += ctx.tokens
                        extra_actions.append("attached table footnote for numerical completeness")
            for rel_nb in graph.neighbors(n.node_id, {"CONTRADICTS", "SUPERSEDES"}):
                if rel_nb.node_id not in existing and (used_tokens + rel_nb.tokens) <= token_budget + 240:
                    selected.append(rel_nb)
                    existing.add(rel_nb.node_id)
                    used_tokens += rel_nb.tokens
                    extra_actions.append(f"attached graph-linked CONTRADICTS/SUPERSEDES {rel_nb.granularity} node")
        cur_suff = check_sufficiency(selected, intent, expansion_actions=extra_actions)

    rendered = _render_capsule_content(selected)
    cap_tokens = estimate_tokens(rendered)
    base = max(baseline_tokens, cap_tokens, 1)
    comp = max(0.0, (base - cap_tokens) / base)

    # Record graph edges touching selected nodes
    sel_id_set = {n.node_id for n in selected}
    used_edges = [
        e.to_dict()
        for e in graph.edges
        if (e.source_id in sel_id_set and e.target_id in sel_id_set)
        or (e.source_id in sel_id_set and e.relation in {"HAS_UNIT", "HAS_PERIOD", "HAS_FOOTNOTE", "SUPERSEDES", "CONTRADICTS"})
    ][:24]

    provenance = [
        {
            "node_id": n.node_id,
            "slice_id": n.slice_id,
            "url": n.url,
            "heading_path": n.heading_path,
            "granularity": n.granularity,
            "location": n.location,
            "units": n.units,
            "currency": n.currency,
            "periods": n.periods,
            "flags": n.flags,
        }
        for n in selected
    ]
    cap_id = "cap_" + hashlib.sha256(
        (intent.raw + "|" + "|".join(n.node_id for n in selected)).encode("utf-8")
    ).hexdigest()[:12]

    primary_slice_id = selected[0].slice_id if selected else None
    return EvidenceCapsule(
        capsule_id=cap_id,
        intent_type=intent.intent_type,
        primary_slice_id=primary_slice_id,
        selected_nodes=selected,
        rendered_content=rendered,
        tokens=cap_tokens,
        baseline_tokens=baseline_tokens,
        compression_ratio=round(comp, 4),
        sufficiency=cur_suff,
        provenance=provenance,
        graph_edges_used=used_edges,
        expansion_reasons=list(cur_suff.expansion_actions),
    )
