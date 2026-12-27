"""VeriFetch AI Evidence Intelligence Layer: AHER, Evidence Graph, Sufficiency & Capsules."""

from app.evidence.aher import (
    EvidenceIntent,
    EvidenceNode,
    ScoredNode,
    build_hierarchy,
    build_query_focused_hierarchy,
    classify_evidence_intent,
    expand_query_aliases,
    retrieve_nodes,
)
from app.evidence.capsule import EvidenceCapsule, select_minimum_sufficient_capsule
from app.evidence.graph import EvidenceEdge, EvidenceGraph, build_evidence_graph
from app.evidence.sufficiency import (
    SufficiencyReport,
    check_sufficiency,
    expand_until_sufficient,
)

__all__ = [
    "EvidenceCapsule",
    "EvidenceEdge",
    "EvidenceGraph",
    "EvidenceIntent",
    "EvidenceNode",
    "ScoredNode",
    "SufficiencyReport",
    "build_evidence_graph",
    "build_hierarchy",
    "build_query_focused_hierarchy",
    "check_sufficiency",
    "classify_evidence_intent",
    "expand_query_aliases",
    "expand_until_sufficient",
    "retrieve_nodes",
    "select_minimum_sufficient_capsule",
]
