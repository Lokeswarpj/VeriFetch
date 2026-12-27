"""Innovation 2 — Provenance-Aware Evidence Graph.

Distinguishes:
  - structural edges (origin="structural"): directly extracted from DOM/PDF/table layout
      CONTAINS, BELONGS_TO, HAS_ROW, HAS_COLUMN, HAS_UNIT, HAS_PERIOD, HAS_FOOTNOTE, REFERENCES
  - inferred edges (origin="inferred"): deterministic, evidence-backed semantic relationships
      SUPERSEDES, SUPPORTS, CONTRADICTS (never emitted without explicit evidence_note)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from app.evidence.aher import EvidenceNode
from app.extract.structure import ExtractedDocument
from app.safety.verify import verify_claim_against_evidence

EdgeOrigin = Literal["structural", "inferred"]
EdgeRelation = Literal[
    "CONTAINS",
    "BELONGS_TO",
    "HAS_ROW",
    "HAS_COLUMN",
    "HAS_UNIT",
    "HAS_PERIOD",
    "HAS_FOOTNOTE",
    "REFERENCES",
    "SUPERSEDES",
    "SUPPORTS",
    "CONTRADICTS",
]

_SUPERSEDE_CUE_RE = re.compile(
    r"\b(supersedes?|replaces?|obsoletes?|amends?|suspends?|repeals?|updated\s+by|revokes?)\b",
    re.I,
)
_REF_ID_RE = re.compile(r"\b(?:ordinance\s+)?(\d{2,4}/[A-Z]{2,4}|RFC\s*\d{3,5}|Section\s+\d+(?:\.\d+)*|Table\s+\d+(?:\.\d+)*)\b", re.I)


@dataclass(frozen=True)
class EvidenceEdge:
    source_id: str
    target_id: str
    relation: EdgeRelation
    origin: EdgeOrigin  # "structural" | "inferred"
    weight: float = 1.0
    evidence_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "target_id": self.target_id,
            "relation": self.relation,
            "origin": self.origin,
            "weight": round(self.weight, 3),
            "evidence_note": self.evidence_note,
        }


@dataclass
class EvidenceGraph:
    nodes: dict[str, EvidenceNode] = field(default_factory=dict)
    edges: list[EvidenceEdge] = field(default_factory=list)
    _out: dict[str, list[EvidenceEdge]] = field(default_factory=dict, repr=False)
    _in: dict[str, list[EvidenceEdge]] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._rebuild_index()

    def _rebuild_index(self) -> None:
        self._out = {}
        self._in = {}
        for edge in self.edges:
            self._out.setdefault(edge.source_id, []).append(edge)
            self._in.setdefault(edge.target_id, []).append(edge)

    def add_edge(self, edge: EvidenceEdge) -> None:
        self.edges.append(edge)
        self._out.setdefault(edge.source_id, []).append(edge)
        self._in.setdefault(edge.target_id, []).append(edge)

    def outgoing(self, node_id: str, relations: set[str] | None = None) -> list[EvidenceEdge]:
        es = self._out.get(node_id, [])
        return [e for e in es if relations is None or e.relation in relations]

    def incoming(self, node_id: str, relations: set[str] | None = None) -> list[EvidenceEdge]:
        es = self._in.get(node_id, [])
        return [e for e in es if relations is None or e.relation in relations]

    def neighbors(self, node_id: str, relations: set[str] | None = None) -> list[EvidenceNode]:
        seen: set[str] = set()
        out: list[EvidenceNode] = []
        for e in self.outgoing(node_id, relations):
            if e.target_id in self.nodes and e.target_id not in seen:
                seen.add(e.target_id)
                out.append(self.nodes[e.target_id])
        for e in self.incoming(node_id, relations):
            if e.source_id in self.nodes and e.source_id not in seen:
                seen.add(e.source_id)
                out.append(self.nodes[e.source_id])
        return out

    def ancestors(self, node_id: str, max_depth: int = 5) -> list[EvidenceNode]:
        out: list[EvidenceNode] = []
        cur = self.nodes.get(node_id)
        depth = 0
        while cur and cur.parent_id and depth < max_depth:
            parent = self.nodes.get(cur.parent_id)
            if not parent:
                break
            out.append(parent)
            cur = parent
            depth += 1
        return out

    def table_context_for_row(self, row_node_id: str) -> list[EvidenceNode]:
        """Retrieve parent table, caption, unit/period nodes, and footnotes for a table row/cell."""
        node = self.nodes.get(row_node_id)
        if not node:
            return []
        table_node = node
        if node.granularity == "cell" and node.parent_id:
            parent_row = self.nodes.get(node.parent_id)
            if parent_row and parent_row.parent_id:
                table_node = self.nodes.get(parent_row.parent_id) or table_node
        elif node.granularity == "row" and node.parent_id:
            table_node = self.nodes.get(node.parent_id) or table_node
        if table_node.granularity != "table":
            return []

        ctx: list[EvidenceNode] = []
        for e in self.outgoing(table_node.node_id, {"HAS_FOOTNOTE", "HAS_UNIT", "HAS_PERIOD", "CONTAINS"}):
            target = self.nodes.get(e.target_id)
            if target and target.granularity in {"caption", "footnote"}:
                ctx.append(target)
        return ctx

    def footnotes_for(self, node_id: str) -> list[EvidenceNode]:
        out: list[EvidenceNode] = []
        for e in self.outgoing(node_id, {"HAS_FOOTNOTE", "REFERENCES"}):
            t = self.nodes.get(e.target_id)
            if t and t.granularity == "footnote":
                out.append(t)
        return out

    def superseding_chain(self, node_id: str) -> list[EvidenceNode]:
        """Find nodes that supersede/amend/suspend this node, or that this node supersedes."""
        return self.neighbors(node_id, {"SUPERSEDES"})

    def stats(self) -> dict[str, Any]:
        by_rel: dict[str, int] = {}
        structural = 0
        inferred = 0
        for e in self.edges:
            by_rel[e.relation] = by_rel.get(e.relation, 0) + 1
            if e.origin == "structural":
                structural += 1
            else:
                inferred += 1
        return {
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "structural_edges": structural,
            "inferred_edges": inferred,
            "by_relation": by_rel,
        }

    def to_dict(self, max_nodes: int = 80, max_edges: int = 120) -> dict[str, Any]:
        ordered_nodes = list(self.nodes.values())[:max_nodes]
        kept_ids = {n.node_id for n in ordered_nodes}
        kept_edges = [
            e.to_dict() for e in self.edges
            if e.source_id in kept_ids and e.target_id in kept_ids
        ][:max_edges]
        return {
            "stats": self.stats(),
            "nodes": [n.to_dict() for n in ordered_nodes],
            "edges": kept_edges,
        }


def build_evidence_graph(
    nodes: list[EvidenceNode],
    doc: ExtractedDocument | None = None,
    *,
    run_claim_pairs: bool = True,
) -> EvidenceGraph:
    """Build a provenance-aware Evidence Graph with strict structural vs inferred edge labeling."""
    node_map = {n.node_id: n for n in nodes}
    edges: list[EvidenceEdge] = []

    # 1. Structural parent-child, table-row, row-cell, footnote, unit & period edges
    table_footnotes: dict[str, list[EvidenceNode]] = {}
    ref_targets: dict[str, list[EvidenceNode]] = {}

    for node in nodes:
        if node.parent_id and node.parent_id in node_map:
            parent = node_map[node.parent_id]
            rel: EdgeRelation = "CONTAINS"
            if parent.granularity == "table" and node.granularity == "row":
                rel = "HAS_ROW"
            elif parent.granularity == "row" and node.granularity == "cell":
                rel = "HAS_COLUMN"
            elif parent.granularity == "table" and node.granularity == "footnote":
                rel = "HAS_FOOTNOTE"
                table_footnotes.setdefault(parent.node_id, []).append(node)
            edges.append(EvidenceEdge(parent.node_id, node.node_id, rel, "structural", 1.0, f"{parent.granularity}->{node.granularity}"))
            edges.append(EvidenceEdge(node.node_id, parent.node_id, "BELONGS_TO", "structural", 0.9, f"{node.granularity}->{parent.granularity}"))

        # Record identifier anchors for internal cross-reference & superseding detection
        if node.granularity in {"row", "paragraph", "sentence", "table", "section", "subsection"}:
            for ref_m in _REF_ID_RE.finditer(node.text[:300]):
                key = ref_m.group(1).lower().replace(" ", "")
                ref_targets.setdefault(key, []).append(node)

        # Attach structural unit/period attribute self-references onto rows/tables
        if node.granularity in {"table", "row"} and (node.units or node.currency):
            table_id = node.parent_id if node.granularity == "row" and node.parent_id else node.node_id
            if table_id in node_map and node.granularity == "row":
                edges.append(
                    EvidenceEdge(
                        node.node_id,
                        table_id,
                        "HAS_UNIT",
                        "structural",
                        0.95,
                        f"unit={node.units or 'unspecified'} currency={node.currency or 'none'}",
                    )
                )
        if node.granularity == "row" and node.periods and node.parent_id and node.parent_id in node_map:
            edges.append(
                EvidenceEdge(
                    node.node_id,
                    node.parent_id,
                    "HAS_PERIOD",
                    "structural",
                    0.95,
                    f"periods={', '.join(node.periods[:4])}",
                )
            )

    # 2. Structural REFERENCES edges: table rows/cells referencing footnote markers [1], *, †, etc.
    for t_id, fns in table_footnotes.items():
        t_node = node_map.get(t_id)
        if not t_node:
            continue
        for child_id in t_node.children_ids:
            child = node_map.get(child_id)
            if not child or child.granularity != "row":
                continue
            for fn in fns:
                marker_m = re.match(r"^\s*(\[\d+\]|\(\d+\)|\d+[\.\)]|\*|†|‡)", fn.text)
                if marker_m:
                    mk = marker_m.group(1).strip(".")
                    if mk in child.text:
                        edges.append(EvidenceEdge(child.node_id, fn.node_id, "HAS_FOOTNOTE", "structural", 1.0, f"Footnote marker {mk}"))
                else:
                    edges.append(EvidenceEdge(child.node_id, fn.node_id, "REFERENCES", "structural", 0.5, "Table-level footnote"))

    # 3. Inferred SUPERSEDES edges (strictly evidence-backed by explicit amendment/suspension verb + shared identifier!)
    candidate_rules = [n for n in nodes if n.granularity in {"row", "sentence", "paragraph"}]
    for src in candidate_rules[:80]:
        cue_m = _SUPERSEDE_CUE_RE.search(src.text)
        if not cue_m:
            continue
        verb = cue_m.group(1).lower()
        for ref_m in _REF_ID_RE.finditer(src.text):
            key = ref_m.group(1).lower().replace(" ", "")
            for tgt in ref_targets.get(key, []):
                if tgt.node_id == src.node_id or tgt.parent_id == src.node_id or src.parent_id == tgt.node_id:
                    continue
                if tgt.granularity in {"row", "sentence", "paragraph"}:
                    edges.append(
                        EvidenceEdge(
                            src.node_id,
                            tgt.node_id,
                            "SUPERSEDES",
                            "inferred",
                            0.9,
                            f"Explicit '{verb}' referencing '{ref_m.group(1)}'",
                        )
                    )
                    if len(edges) > 2500:
                        break

    # 4. Inferred SUPPORTS / CONTRADICTS edges among sibling high-signal claims sharing an entity & metric
    if not run_claim_pairs:
        return EvidenceGraph(nodes=node_map, edges=edges)
    entity_buckets: dict[str, list[EvidenceNode]] = {}
    for n in candidate_rules[:60]:
        if n.granularity == "sentence" or n.granularity == "paragraph":
            for e in n.entities[:2]:
                el = e.lower()
                if len(el) >= 4:
                    entity_buckets.setdefault(el, []).append(n)

    seen_pairs: set[tuple[str, str]] = set()
    for _ent, bucket in entity_buckets.items():
        if len(bucket) < 2 or len(bucket) > 8:
            continue
        for i in range(len(bucket)):
            for j in range(i + 1, len(bucket)):
                a, b = bucket[i], bucket[j]
                if a.node_id == b.node_id or a.parent_id == b.node_id or b.parent_id == a.node_id or (a.node_id, b.node_id) in seen_pairs:
                    continue
                if not re.search(r"\d", a.text) or not re.search(r"\d", b.text):
                    continue
                ver = verify_claim_against_evidence(a.text[:220], b.text[:350])
                if ver.verdict == "contradicted" and ver.entity_overlap >= 0.45:
                    seen_pairs.add((a.node_id, b.node_id))
                    edges.append(
                        EvidenceEdge(
                            a.node_id,
                            b.node_id,
                            "CONTRADICTS",
                            "inferred",
                            ver.entity_overlap,
                            ver.reason,
                        )
                    )
                elif ver.verdict == "supported" and ver.entity_overlap >= 0.65 and ver.number_match is True:
                    seen_pairs.add((a.node_id, b.node_id))
                    edges.append(
                        EvidenceEdge(
                            a.node_id,
                            b.node_id,
                            "SUPPORTS",
                            "inferred",
                            ver.entity_overlap,
                            ver.reason,
                        )
                    )
                if len(seen_pairs) >= 40:
                    break

    return EvidenceGraph(nodes=node_map, edges=edges)
