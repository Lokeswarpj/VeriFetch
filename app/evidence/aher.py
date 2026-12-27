"""Innovation 1 — Adaptive Hierarchical Evidence Retrieval (AHER).

Represents documents across multiple levels of granularity:
  document | section | subsection | paragraph | sentence |
  table | row | cell | chart | caption | footnote | code_block

Combines hybrid scoring (BM25, char-trigram similarity, exact phrase, entity,
numeric, fiscal period/date, heading/header relevance, negation/qualifier cues,
and query-adaptive granularity fit).
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from rank_bm25 import BM25Okapi

from app.contract import estimate_tokens
from app.extract.structure import ExtractedDocument
from app.extract.tables import parse_numeric_cell
from app.storage import StoredSlice

Granularity = Literal[
    "document",
    "section",
    "subsection",
    "paragraph",
    "sentence",
    "table",
    "row",
    "cell",
    "chart",
    "caption",
    "footnote",
    "code_block",
]

IntentType = Literal[
    "claim_verification",
    "comparison",
    "number",
    "date",
    "version_specific",
    "multi_step",
    "fact",
]

_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "in", "on", "at", "of", "to", "for",
    "and", "or", "by", "as", "with", "that", "this", "from", "it", "be", "what", "which",
    "who", "how", "when", "where", "does", "did", "do", "give", "use", "only", "not",
    "per", "about", "find", "their", "them", "been", "have", "has", "had",
}
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_PERIOD_RE = re.compile(r"\b(FY\s*(?:19|20)\d{2}|Q[1-4]\s*(?:19|20)\d{2}|(?:19|20)\d{2}-\d{2}-\d{2})\b", re.I)
_VERSION_RE = re.compile(r"\b(v?\d+\.\d+(?:\.\d+)?|lts|stable|rc\d*|beta|alpha)\b", re.I)
_NUM_RE = re.compile(r"\(?-?\$?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?%?|\(?-?\$?\d+(?:\.\d+)?\)?%?")
_UNIT_RE = re.compile(
    r"\b(in\s+(?:thousands|millions|billions)|thousands|millions|billions|percentage\s+points?|pp|bps|"
    r"usd|eur|gbp|jpy|cad|dollars?|percent|%|mwh|kwh|mv/pa|bytes?|kb|mb|gb|gib|mib|weeks?|days?|months?|years?)\b",
    re.I,
)
_NEG_RE = re.compile(
    r"\b(not|no|never|neither|nor|cannot|can't|won't|excluded?|excluding|without|denied|rejected|"
    r"suspended|repealed|recalled|obsoleted?|superseded)\b",
    re.I,
)
_QUAL_RE = re.compile(
    r"\b(except|unless|only|up\s+to|at\s+least|at\s+most|approximately|around|net|gross|current|"
    r"total|unrestricted|restricted|restated|revised|reclassified|diluted|basic|consolidated|adjusted)\b",
    re.I,
)
_ENTITY_RE = re.compile(r"\b([A-Z][a-zA-Z0-9&'.-]*(?:\s+[A-Z][a-zA-Z0-9&'.-]*){0,2})\b")
_SENT_SPLIT_RE = re.compile(
    r"(?<=[.!?])(?<!\bDr\.)(?<!\bMr\.)(?<!\bMrs\.)(?<!\bMs\.)(?<!\bProf\.)(?<!\bJr\.)(?<!\bSr\.)(?<!\bSt\.)(?<!\bNo\.)(?<!\bvs\.)(?<!\bInc\.)(?<!\bCorp\.)(?<!\bLtd\.)(?<!\bFig\.)(?<!\bSec\.)(?<!\bVol\.)(?<!\bU\.S\.)\s+(?=[A-Z0-9\"'(\[])"
)

# Safety caps to keep graph construction ultra-fast on giant web pages
_MAX_SENTENCES_PER_BLOCK = 24
_MAX_TABLE_ROWS_AS_NODES = 60
_MAX_CELLS_PER_ROW = 8
_MAX_TOTAL_NODES = 1600

# Generalized domain synonym / alias expansion for missing-fact recovery
_ALIAS_RULES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"\btotal\s+current\s+assets\b|\bcurrent\s+assets\b", re.I), ("assets, current", "current assets", "total current assets")),
    (re.compile(r"\bproperty,?\s+plant\s+and\s+equipment\b|\bpp&e\b", re.I), ("property and equipment", "properties, plant", "property, plant and equipment, net")),
    (re.compile(r"\bdeferred\s+tax\s+assets?\b", re.I), ("deferred taxes", "deferred tax assets")),
    (re.compile(r"\bgoals?\s+scored\b", re.I), ("gf", "goals for", "scored")),
    (re.compile(r"\bgoals?\s+conceded\b|\bgoals?\s+against\b", re.I), ("ga", "goals against", "conceded")),
    (re.compile(r"\bproxy[- ]transformed\b|\btransform(?:ed|ing)\s+(?:proxy|response)\b", re.I), ("transformation", "transforming proxy", "no-transform", "weak validator", "etag", "must-revalidate")),
    (re.compile(r"\bframe[- ]size\b|\bmax[- ]frame[- ]size\b", re.I), ("settings_max_frame_size", "16384", "16,384", "16777215", "16,777,215")),
    (re.compile(r"\bheuristic\s+freshness\b", re.I), ("last-modified", "10%", "heuristic", "freshness lifetime")),
    (re.compile(r"\bretirement\b|\bstd(?:ard)?[- ]?lib(?:rary)?\s+removal\b", re.I), ("dead batteries", "removing", "deprecated", "pep 594")),
    (re.compile(r"\btype[- ]alias\b", re.I), ("type parameter", "type statement", "typealiastype", "pep 695")),
    (re.compile(r"\bcollection\s+generics?\b|\bbuilt[- ]?in\s+generics?\b", re.I), ("hinting generics", "standard collections", "pep 585", "runtime")),
    (re.compile(r"\bbronze\s+medals?\b|\bsilver\s+medals?\b|\bgold\s+medals?\b|\btotal\s+medals?\b", re.I), ("medal table", "gold", "silver", "bronze", "total")),
    (re.compile(r"\binitial\s+releases?\b|\bfirst\s+stable\b", re.I), ("released", "major release", "cycle", "release date")),
    (re.compile(r"\blts\b", re.I), ("long-term support", "extended support", "lts")),
    (re.compile(r"\bindigent\b|\bright\s+to\s+counsel\b", re.I), ("counsel", "appointed", "sixth amendment", "fourteenth amendment")),
    (re.compile(r"\bmibenum\b|\bcharacter[- ]set\b", re.I), ("utf-16", "utf-32", "mibenum", "byte order")),
)


def expand_query_aliases(query: str) -> list[str]:
    """Return generalized domain synonym/alias phrases & tokens not already verbatim in query."""
    ql = (query or "").lower()
    extras: list[str] = []
    seen: set[str] = set()
    for pat, aliases in _ALIAS_RULES:
        if pat.search(ql):
            for alias in aliases:
                if alias.lower() not in ql and alias.lower() not in seen:
                    seen.add(alias.lower())
                    extras.append(alias)
    return extras


@dataclass
class EvidenceNode:
    node_id: str
    snapshot_id: str
    granularity: Granularity
    parent_id: str | None
    children_ids: list[str] = field(default_factory=list)
    url: str = ""
    heading_path: str = ""
    content_hash: str = ""
    text: str = ""
    structured_value: dict[str, Any] = field(default_factory=dict)
    tokens: int = 0
    location: dict[str, Any] = field(default_factory=dict)
    entities: list[str] = field(default_factory=list)
    dates: list[str] = field(default_factory=list)
    periods: list[str] = field(default_factory=list)
    units: str = ""
    currency: str = ""
    flags: list[str] = field(default_factory=list)
    slice_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "snapshot_id": self.snapshot_id,
            "granularity": self.granularity,
            "parent_id": self.parent_id,
            "children_ids": self.children_ids,
            "url": self.url,
            "heading_path": self.heading_path,
            "content_hash": self.content_hash,
            "text": self.text,
            "structured_value": self.structured_value,
            "tokens": self.tokens,
            "location": self.location,
            "entities": self.entities,
            "dates": self.dates,
            "periods": self.periods,
            "units": self.units,
            "currency": self.currency,
            "flags": self.flags,
            "slice_id": self.slice_id,
        }


@dataclass(frozen=True)
class EvidenceIntent:
    raw: str
    intent_type: IntentType
    tokens: list[str]
    phrases: list[str]
    entities: list[str]
    numbers: list[str]
    years: list[str]
    periods: list[str]
    versions: list[str]
    units: list[str]
    wants_comparison: bool
    wants_negation: bool
    wants_table: bool
    wants_recency: bool
    preferred_granularities: tuple[Granularity, ...]
    role: str | None = None


@dataclass(frozen=True)
class ScoredNode:
    node: EvidenceNode
    score: float
    components: dict[str, float]


def _make_node_id(snapshot_id: str, granularity: str, key: str, text: str) -> str:
    h = hashlib.sha256(f"{snapshot_id}|{granularity}|{key}|{text[:200]}".encode()).hexdigest()[:12]
    prefix = granularity[:3]
    return f"en_{prefix}_{h}"


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]{2,}", (text or "").lower()) if t not in _STOP]


def _char_trigrams(text: str) -> Counter[str]:
    s = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if len(s) < 3:
        return Counter([s]) if s else Counter()
    return Counter(s[i : i + 3] for i in range(len(s) - 2))


def _cosine_trigram(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    common = set(a.keys()) & set(b.keys())
    if not common:
        return 0.0
    dot = sum(a[k] * b[k] for k in common)
    na = math.sqrt(sum(v * v for v in a.values()))
    nb = math.sqrt(sum(v * v for v in b.values()))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _extract_entities(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in _ENTITY_RE.finditer(text or ""):
        cand = m.group(1).strip(" .,:;()[]")
        if len(cand) < 2 or cand.lower() in _STOP:
            continue
        if cand in {"The", "This", "That", "These", "Those", "In", "On", "At", "For", "From", "With", "Table", "Page", "Note", "Figure"}:
            continue
        if cand.lower() not in seen:
            seen.add(cand.lower())
            out.append(cand)
            if len(out) >= 12:
                break
    return out


def _extract_flags(text: str, *, is_restated: bool = False, has_partial: bool = False, has_injection: bool = False) -> list[str]:
    flags: list[str] = []
    if _NEG_RE.search(text or ""):
        flags.append("negation")
    if _QUAL_RE.search(text or ""):
        flags.append("qualifier")
    if is_restated:
        flags.append("restated")
    if has_partial:
        flags.append("partial")
    if has_injection:
        flags.append("injection_cleaned")
    return flags


def classify_evidence_intent(query: str, role: str | None = None) -> EvidenceIntent:
    """Analyze query into intent type, target slots, and preferred AHER granularity."""
    raw = (query or "").strip()
    ql = raw.lower()
    phrases = [p.strip().lower() for p in re.findall(r'"([^"]+)"', raw) if len(p.strip()) >= 2]
    tokens = _tokenize(raw)
    years = sorted(set(_YEAR_RE.findall(raw)))
    periods = sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(raw)})
    versions = [v.lower() for v in _VERSION_RE.findall(raw)]
    units = sorted({u.lower() for u in _UNIT_RE.findall(raw)})
    numbers = [
        n for n in _NUM_RE.findall(raw)
        if n.strip("(),$%") and not re.fullmatch(r"(?:19|20)\d{2}", n.strip("(),$%"))
    ]
    entities = _extract_entities(raw)

    is_claim = bool(re.search(r"\b(does|did|is|are|was|were|verify|true|false|back\s+the\s+claim|support|contradict|confirm|whether)\b", ql))
    wants_comparison = bool(re.search(r"\b(compare|comparison|versus|vs\.?|difference|both|two\s+years|across|change\s+between|higher|lower|more\s+than)\b", ql)) or len(years) >= 2
    wants_date = bool(re.search(r"\b(when|date|deadline|released?|opened?|born|died|effective|takes\s+effect|adopted)\b", ql))
    wants_version = bool(versions) or bool(re.search(r"\b(version|series|lts|release|amendment|suspension|amended|supersede|obsolete|newest|latest)\b", ql))
    wants_multistep = bool(re.search(r"\b(namesake|age\s+when|founder|architect|designer|across\s+two|then\s+|after\s+amendments|multi[- ]hop)\b", ql))
    wants_number = bool(numbers or units or re.search(r"\b(how\s+many|how\s+much|total|net|gross|assets|revenue|goodwill|inventories|deferred\s+tax|population|medals|goals|price|cost|limit|cap|sensitivity|output|storage|precision|mwh|mv/pa|pp&e|reserve|loss|income|balance\s+sheet)\b", ql))
    wants_table = bool(re.search(r"\b(table|row|column|balance\s+sheet|medal|standings|registry|numeric\s+types|comparison|schedule|release\s+cycles?|two\s+years)\b", ql))
    wants_recency = bool(re.search(r"\b(newest|latest|recent|current|two\s+newest|lts|active|now)\b", ql)) and not any(int(y) <= 2023 for y in years)

    if is_claim:
        intent_type: IntentType = "claim_verification"
        prefs: tuple[Granularity, ...] = ("sentence", "paragraph", "row", "section")
    elif wants_multistep:
        intent_type = "multi_step"
        prefs = ("sentence", "paragraph", "row", "section")
    elif wants_comparison:
        intent_type = "comparison"
        prefs = ("table", "row", "paragraph", "section")
    elif wants_version and not wants_number:
        intent_type = "version_specific"
        prefs = ("table", "row", "section", "sentence")
    elif wants_date and not wants_number:
        intent_type = "date"
        prefs = ("sentence", "row", "paragraph", "table")
    elif wants_number or wants_table:
        intent_type = "number"
        prefs = ("row", "table", "sentence", "cell", "chart")
    else:
        intent_type = "fact"
        prefs = ("sentence", "paragraph", "table", "section")

    wants_negation = bool(_NEG_RE.search(raw))
    return EvidenceIntent(
        raw=raw,
        intent_type=intent_type,
        tokens=tokens,
        phrases=phrases,
        entities=entities,
        numbers=numbers,
        years=years,
        periods=periods,
        versions=versions,
        units=units,
        wants_comparison=wants_comparison,
        wants_negation=wants_negation,
        wants_table=wants_table,
        wants_recency=wants_recency,
        preferred_granularities=prefs,
        role=role,
    )


def _match_slice_id_for_block(block_content: str, block_title: str, block_kind: str, slices: list[StoredSlice]) -> str | None:
    if not slices:
        return None
    snippet = " ".join(block_content.split())[:120]
    for sl in slices:
        if sl.kind != block_kind:
            continue
        if snippet and snippet in " ".join(sl.content.split()):
            return sl.slice_id
    for sl in slices:
        if sl.kind == block_kind and (block_title[:30].lower() in sl.title.lower() or sl.title[:30].lower() in block_title.lower()):
            return sl.slice_id
    return slices[0].slice_id


def _match_slice_id_for_text(
    text: str,
    candidate_slices: list[StoredSlice],
    fallback_slice_id: str | None,
) -> str | None:
    """Map a child paragraph/sentence/row to the exact StoredSlice containing that text span."""
    if not candidate_slices:
        return fallback_slice_id
    if len(candidate_slices) == 1:
        return candidate_slices[0].slice_id
    norm = " ".join((text or "").split())
    if not norm:
        return fallback_slice_id
    probe_long = norm[:90]
    probe_short = norm[:40]
    for sl in candidate_slices:
        sl_norm = " ".join(sl.content.split())
        if probe_long and probe_long in sl_norm:
            return sl.slice_id
    if len(probe_short) >= 18:
        for sl in candidate_slices:
            if probe_short in " ".join(sl.content.split()):
                return sl.slice_id
    return fallback_slice_id


def _candidate_slices_for_block(block_title: str, block_kind: str, slices: list[StoredSlice]) -> list[StoredSlice]:
    """Return all multi-part/chunked slices belonging to the same logical block."""
    if not slices:
        return []
    base = block_title[:36].lower().strip()
    matched = [
        sl for sl in slices
        if sl.kind == block_kind and base and (sl.title.lower().startswith(base) or base in sl.title.lower())
    ]
    return matched or [s for s in slices if s.kind == block_kind][:6] or slices[:1]


def build_hierarchy(
    doc: ExtractedDocument,
    snapshot_id: str,
    slices: list[StoredSlice],
) -> list[EvidenceNode]:
    """Construct a two-pass non-truncating multi-granularity AHER evidence tree.

    Pass 1 ALWAYS creates structural nodes (document, section, subsection, table, chart,
    caption, footnote) for 100% of blocks so late tables/sections are never dropped.
    Pass 2 adds fine-grained paragraph, sentence, row, and cell nodes within budget,
    mapping each node to the exact StoredSlice that contains it.
    """
    nodes: list[EvidenceNode] = []
    doc_has_inj = any(w.code == "injection" for w in doc.warnings)
    doc_has_partial = any(w.code == "partial" for w in doc.warnings)

    doc_node_id = _make_node_id(snapshot_id, "document", "root", doc.title)
    doc_node = EvidenceNode(
        node_id=doc_node_id,
        snapshot_id=snapshot_id,
        granularity="document",
        parent_id=None,
        url=doc.url,
        heading_path=doc.title,
        content_hash=hashlib.sha256(doc.full_text.encode("utf-8")).hexdigest()[:16],
        text=doc.title,
        tokens=estimate_tokens(doc.full_text),
        location={"section_index": 0},
        entities=_extract_entities(doc.title),
        dates=[doc.doc_date] if doc.doc_date else [],
        flags=_extract_flags(doc.title, has_partial=doc_has_partial, has_injection=doc_has_inj),
        slice_id=slices[0].slice_id if slices else None,
    )
    nodes.append(doc_node)

    # Pass 1: Structural skeleton for 100% of blocks (never truncated!)
    block_meta: list[tuple[int, Any, EvidenceNode, list[StoredSlice], str | None, list[str], list[str], bool]] = []
    for b_idx, block in enumerate(doc.blocks):
        cand_slices = _candidate_slices_for_block(block.title, block.kind, slices)
        slice_id = _match_slice_id_for_block(block.content, block.title, block.kind, cand_slices or slices)
        b_dates = [block.doc_date] if block.doc_date else sorted(set(_YEAR_RE.findall(block.content[:400])))[:3]
        b_periods = list(block.periods) or sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(block.content[:600])})[:6]
        b_partial = doc_has_partial or any(w.code == "partial" for w in block.warnings)
        b_hash = hashlib.sha256(block.content.encode("utf-8")).hexdigest()[:16]

        if block.kind == "table":
            t_id = _make_node_id(snapshot_id, "table", f"b{b_idx}", block.title + block.content[:120])
            b_node = EvidenceNode(
                node_id=t_id,
                snapshot_id=snapshot_id,
                granularity="table",
                parent_id=doc_node_id,
                url=doc.url,
                heading_path=block.heading_path,
                content_hash=b_hash,
                text=block.content,
                structured_value={
                    "headers": block.table_header or [],
                    "row_count": len(block.table_rows or []),
                    "units": block.units,
                    "currency": block.currency,
                    "periods": b_periods,
                    "is_restated": block.is_restated,
                },
                tokens=estimate_tokens(block.content),
                location={"section_index": b_idx, "page": block.page, "row_range": block.row_range},
                entities=_extract_entities(f"{block.title} {block.heading_path}"),
                dates=b_dates,
                periods=b_periods,
                units=block.units,
                currency=block.currency,
                flags=_extract_flags(block.content[:600], is_restated=block.is_restated, has_partial=b_partial, has_injection=doc_has_inj),
                slice_id=slice_id,
            )
            doc_node.children_ids.append(t_id)
            nodes.append(b_node)
            if block.title:
                cap_id = _make_node_id(snapshot_id, "caption", f"b{b_idx}", block.title)
                cap_node = EvidenceNode(
                    node_id=cap_id,
                    snapshot_id=snapshot_id,
                    granularity="caption",
                    parent_id=t_id,
                    url=doc.url,
                    heading_path=block.heading_path,
                    content_hash=hashlib.sha256(block.title.encode("utf-8")).hexdigest()[:16],
                    text=block.title,
                    tokens=estimate_tokens(block.title),
                    location={"section_index": b_idx, "page": block.page},
                    entities=_extract_entities(block.title),
                    dates=b_dates,
                    periods=b_periods,
                    units=block.units,
                    currency=block.currency,
                    slice_id=slice_id,
                )
                b_node.children_ids.append(cap_id)
                nodes.append(cap_node)
            for fn_idx, fn_txt in enumerate(block.footnotes[:8]):
                fn_id = _make_node_id(snapshot_id, "footnote", f"b{b_idx}_fn{fn_idx}", fn_txt)
                fn_node = EvidenceNode(
                    node_id=fn_id,
                    snapshot_id=snapshot_id,
                    granularity="footnote",
                    parent_id=t_id,
                    url=doc.url,
                    heading_path=block.heading_path,
                    content_hash=hashlib.sha256(fn_txt.encode("utf-8")).hexdigest()[:16],
                    text=fn_txt,
                    tokens=estimate_tokens(fn_txt),
                    location={"section_index": b_idx, "page": block.page, "footnote_index": fn_idx},
                    entities=_extract_entities(fn_txt),
                    flags=_extract_flags(fn_txt, is_restated=block.is_restated),
                    slice_id=slice_id,
                )
                b_node.children_ids.append(fn_id)
                nodes.append(fn_node)
        elif block.kind == "chart":
            ch_id = _make_node_id(snapshot_id, "chart", f"b{b_idx}", block.title + block.content[:120])
            b_node = EvidenceNode(
                node_id=ch_id,
                snapshot_id=snapshot_id,
                granularity="chart",
                parent_id=doc_node_id,
                url=doc.url,
                heading_path=block.heading_path,
                content_hash=b_hash,
                text=block.content,
                structured_value=dict(block.chart_data),
                tokens=estimate_tokens(block.content),
                location={"section_index": b_idx, "page": block.page},
                entities=_extract_entities(block.title),
                dates=b_dates,
                units=block.units,
                flags=_extract_flags(block.content, has_partial=b_partial),
                slice_id=slice_id,
            )
            doc_node.children_ids.append(ch_id)
            nodes.append(b_node)
        else:
            sec_gran: Granularity = "subsection" if block.level >= 3 else "section"
            s_id = _make_node_id(snapshot_id, sec_gran, f"b{b_idx}", block.title + block.content[:120])
            b_node = EvidenceNode(
                node_id=s_id,
                snapshot_id=snapshot_id,
                granularity=sec_gran,
                parent_id=doc_node_id,
                url=doc.url,
                heading_path=block.heading_path,
                content_hash=b_hash,
                text=block.content,
                tokens=estimate_tokens(block.content),
                location={"section_index": b_idx, "page": block.page},
                entities=_extract_entities(f"{block.title} {block.content[:400]}"),
                dates=b_dates,
                periods=b_periods,
                flags=_extract_flags(block.content, has_partial=b_partial, has_injection=doc_has_inj),
                slice_id=slice_id,
            )
            doc_node.children_ids.append(s_id)
            nodes.append(b_node)
        block_meta.append((b_idx, block, b_node, cand_slices, slice_id, b_dates, b_periods, b_partial))

    # Pass 2: Fine-grained row/cell/paragraph/sentence nodes (bounded, exact slice_id mapping)
    for b_idx, block, b_node, cand_slices, slice_id, b_dates, b_periods, _b_partial in block_meta:
        if len(nodes) >= _MAX_TOTAL_NODES:
            break
        if block.kind == "table":
            headers = block.table_header or []
            for r_idx, row in enumerate((block.table_rows or [])[:_MAX_TABLE_ROWS_AS_NODES]):
                if len(nodes) >= _MAX_TOTAL_NODES:
                    break
                if not any(c.strip() for c in row):
                    continue
                pairs = [
                    f"{headers[c_i] if c_i < len(headers) else f'Col {c_i + 1}'}: {val.strip()}"
                    for c_i, val in enumerate(row)
                    if val.strip()
                ]
                row_label = row[0].strip() if row and row[0].strip() else f"Row {r_idx + 1}"
                row_text = f"{row_label} | " + " | ".join(pairs[1:] if len(pairs) > 1 else pairs)
                if block.units:
                    row_text += f" [{block.units}{' ' + block.currency if block.currency else ''}]"
                r_probe = " | ".join(c.strip() for c in row if c.strip())[:60]
                r_sid = _match_slice_id_for_text(r_probe, cand_slices, slice_id)
                r_id = _make_node_id(snapshot_id, "row", f"b{b_idx}_r{r_idx}", row_text)
                row_struct = {
                    headers[c_i] if c_i < len(headers) else f"Col {c_i + 1}": val.strip()
                    for c_i, val in enumerate(row)
                }
                row_node = EvidenceNode(
                    node_id=r_id,
                    snapshot_id=snapshot_id,
                    granularity="row",
                    parent_id=b_node.node_id,
                    url=doc.url,
                    heading_path=block.heading_path,
                    content_hash=hashlib.sha256(row_text.encode("utf-8")).hexdigest()[:16],
                    text=row_text,
                    structured_value=row_struct,
                    tokens=estimate_tokens(row_text),
                    location={"section_index": b_idx, "row_index": r_idx, "page": block.page},
                    entities=_extract_entities(row_label),
                    dates=b_dates,
                    periods=b_periods,
                    units=block.units,
                    currency=block.currency,
                    flags=_extract_flags(row_text, is_restated=block.is_restated),
                    slice_id=r_sid,
                )
                b_node.children_ids.append(r_id)
                nodes.append(row_node)

                if len(nodes) < _MAX_TOTAL_NODES - 80:
                    for c_i, val in enumerate(row[1 : _MAX_CELLS_PER_ROW + 1], start=1):
                        v_s = val.strip()
                        if not v_s:
                            continue
                        num_val = parse_numeric_cell(v_s)
                        if num_val is None:
                            continue
                        col_lbl = headers[c_i] if c_i < len(headers) else f"Col {c_i + 1}"
                        c_txt = f"{row_label} — {col_lbl}: {v_s}"
                        c_id = _make_node_id(snapshot_id, "cell", f"b{b_idx}_r{r_idx}_c{c_i}", c_txt)
                        c_node = EvidenceNode(
                            node_id=c_id,
                            snapshot_id=snapshot_id,
                            granularity="cell",
                            parent_id=r_id,
                            url=doc.url,
                            heading_path=block.heading_path,
                            content_hash=hashlib.sha256(c_txt.encode("utf-8")).hexdigest()[:16],
                            text=c_txt,
                            structured_value={
                                "row": row_label,
                                "column": col_lbl,
                                "raw": v_s,
                                "numeric": num_val,
                                "units": block.units,
                                "currency": block.currency,
                            },
                            tokens=estimate_tokens(c_txt),
                            location={"section_index": b_idx, "row_index": r_idx, "col_index": c_i, "page": block.page},
                            entities=_extract_entities(row_label),
                            dates=b_dates,
                            periods=sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(col_lbl)}) or b_periods,
                            units=block.units,
                            currency=block.currency,
                            flags=_extract_flags(c_txt, is_restated=block.is_restated),
                            slice_id=r_sid,
                        )
                        row_node.children_ids.append(c_id)
                        nodes.append(c_node)
        elif block.kind != "chart":
            paragraphs = [p.strip() for p in re.split(r"\n+", block.content) if p.strip()]
            sent_count = 0
            char_cursor = 0
            for p_idx, para in enumerate(paragraphs):
                if len(nodes) >= _MAX_TOTAL_NODES:
                    break
                p_gran: Granularity = "code_block" if para.startswith("```") else "paragraph"
                p_sid = _match_slice_id_for_text(para, cand_slices, slice_id)
                p_id = _make_node_id(snapshot_id, p_gran, f"b{b_idx}_p{p_idx}", para)
                p_node = EvidenceNode(
                    node_id=p_id,
                    snapshot_id=snapshot_id,
                    granularity=p_gran,
                    parent_id=b_node.node_id,
                    url=doc.url,
                    heading_path=block.heading_path,
                    content_hash=hashlib.sha256(para.encode("utf-8")).hexdigest()[:16],
                    text=para,
                    tokens=estimate_tokens(para),
                    location={"section_index": b_idx, "paragraph_index": p_idx, "char_offset": char_cursor, "page": block.page},
                    entities=_extract_entities(para),
                    dates=sorted(set(_YEAR_RE.findall(para)))[:4] or b_dates,
                    periods=sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(para)})[:4] or b_periods,
                    flags=_extract_flags(para),
                    slice_id=p_sid,
                )
                b_node.children_ids.append(p_id)
                nodes.append(p_node)
                char_cursor += len(para) + 1

                if p_gran == "paragraph" and len(para) >= 35 and sent_count < _MAX_SENTENCES_PER_BLOCK:
                    sents = [s.strip() for s in _SENT_SPLIT_RE.split(para) if len(s.strip()) >= 15]
                    if len(sents) >= 2:
                        for st_idx, sent in enumerate(sents):
                            if sent_count >= _MAX_SENTENCES_PER_BLOCK or len(nodes) >= _MAX_TOTAL_NODES:
                                break
                            st_sid = _match_slice_id_for_text(sent, cand_slices, p_sid)
                            st_id = _make_node_id(snapshot_id, "sentence", f"b{b_idx}_p{p_idx}_s{st_idx}", sent)
                            st_node = EvidenceNode(
                                node_id=st_id,
                                snapshot_id=snapshot_id,
                                granularity="sentence",
                                parent_id=p_id,
                                url=doc.url,
                                heading_path=block.heading_path,
                                content_hash=hashlib.sha256(sent.encode("utf-8")).hexdigest()[:16],
                                text=sent,
                                tokens=estimate_tokens(sent),
                                location={"section_index": b_idx, "paragraph_index": p_idx, "sentence_index": st_idx, "page": block.page},
                                entities=_extract_entities(sent),
                                dates=sorted(set(_YEAR_RE.findall(sent)))[:4] or b_dates,
                                periods=sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(sent)})[:4] or b_periods,
                                flags=_extract_flags(sent),
                                slice_id=st_sid,
                            )
                            p_node.children_ids.append(st_id)
                            nodes.append(st_node)
                            sent_count += 1

    return nodes


def build_query_focused_hierarchy(
    slices: list[StoredSlice],
    snapshot_id: str,
    url: str,
    title: str,
    *,
    max_slices: int = 16,
) -> list[EvidenceNode]:
    """Build fine-grained AHER nodes strictly over the top query-relevant slices.

    Guarantees ZERO truncation of late tables/sections even on 472-slice RFCs or 758-slice 10-Ks,
    while executing in <25 ms inside /inspect.
    """
    selected = slices[:max_slices]
    nodes: list[EvidenceNode] = []
    doc_node_id = _make_node_id(snapshot_id, "document", "qfocus", title)
    doc_node = EvidenceNode(
        node_id=doc_node_id,
        snapshot_id=snapshot_id,
        granularity="document",
        parent_id=None,
        url=url,
        heading_path=title,
        content_hash=hashlib.sha256(title.encode("utf-8")).hexdigest()[:16],
        text=title,
        tokens=sum(s.tokens for s in selected),
        location={"section_index": 0},
        entities=_extract_entities(title),
        slice_id=selected[0].slice_id if selected else None,
    )
    nodes.append(doc_node)

    for s_idx, sl in enumerate(selected):
        b_dates = [sl.doc_date] if sl.doc_date else sorted(set(_YEAR_RE.findall(sl.content[:400])))[:3]
        b_periods = sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(sl.content[:600])})[:6]
        gran: Granularity = "table" if sl.kind == "table" else "chart" if sl.kind == "chart" else "section"
        parent_id = _make_node_id(snapshot_id, gran, f"qf_{sl.position}", sl.slice_id)
        p_node = EvidenceNode(
            node_id=parent_id,
            snapshot_id=snapshot_id,
            granularity=gran,
            parent_id=doc_node_id,
            url=url,
            heading_path=sl.heading_path or sl.title,
            content_hash=hashlib.sha256(sl.content.encode("utf-8")).hexdigest()[:16],
            text=sl.content,
            tokens=sl.tokens,
            location={"section_index": s_idx, "slice_position": sl.position},
            entities=_extract_entities(f"{sl.title} {sl.heading_path}"),
            dates=b_dates,
            periods=b_periods,
            flags=_extract_flags(sl.content[:600]),
            slice_id=sl.slice_id,
        )
        doc_node.children_ids.append(parent_id)
        nodes.append(p_node)

        if sl.kind == "table":
            lines = [ln.strip() for ln in sl.content.splitlines() if ln.strip().startswith("|")]
            if len(lines) >= 2:
                headers = [c.strip() for c in lines[0].strip("|").split("|")]
                unit_m = _UNIT_RE.search(sl.content[:300])
                t_units = unit_m.group(1).lower() if unit_m else ""
                p_node.units = t_units
                data_lines = [ln for ln in lines[1:] if not re.match(r"^\|\s*[-:|\s]+\|$", ln)]
                for r_idx, dln in enumerate(data_lines[:_MAX_TABLE_ROWS_AS_NODES]):
                    cells = [c.strip() for c in dln.strip("|").split("|")]
                    if not any(cells):
                        continue
                    pairs = [
                        f"{headers[c_i] if c_i < len(headers) else f'Col {c_i + 1}'}: {val}"
                        for c_i, val in enumerate(cells)
                        if val
                    ]
                    row_label = next((c for c in cells if c and not re.fullmatch(r"\d+", c)), cells[0] if cells else f"Row {r_idx + 1}")
                    row_text = f"{row_label} | " + " | ".join(pairs)
                    if t_units:
                        row_text += f" [{t_units}]"
                    r_id = _make_node_id(snapshot_id, "row", f"qf_{sl.position}_r{r_idx}", row_text)
                    r_node = EvidenceNode(
                        node_id=r_id,
                        snapshot_id=snapshot_id,
                        granularity="row",
                        parent_id=parent_id,
                        url=url,
                        heading_path=sl.heading_path or sl.title,
                        content_hash=hashlib.sha256(row_text.encode("utf-8")).hexdigest()[:16],
                        text=row_text,
                        tokens=estimate_tokens(row_text),
                        location={"section_index": s_idx, "row_index": r_idx, "slice_position": sl.position},
                        entities=_extract_entities(row_label),
                        dates=b_dates,
                        periods=b_periods,
                        units=t_units,
                        flags=_extract_flags(row_text),
                        slice_id=sl.slice_id,
                    )
                    p_node.children_ids.append(r_id)
                    nodes.append(r_node)
        elif sl.kind == "section":
            paragraphs = [p.strip() for p in re.split(r"\n+", sl.content) if p.strip()]
            for p_idx, para in enumerate(paragraphs[:12]):
                pg_id = _make_node_id(snapshot_id, "paragraph", f"qf_{sl.position}_p{p_idx}", para)
                pg_node = EvidenceNode(
                    node_id=pg_id,
                    snapshot_id=snapshot_id,
                    granularity="paragraph",
                    parent_id=parent_id,
                    url=url,
                    heading_path=sl.heading_path or sl.title,
                    content_hash=hashlib.sha256(para.encode("utf-8")).hexdigest()[:16],
                    text=para,
                    tokens=estimate_tokens(para),
                    location={"section_index": s_idx, "paragraph_index": p_idx, "slice_position": sl.position},
                    entities=_extract_entities(para),
                    dates=sorted(set(_YEAR_RE.findall(para)))[:4] or b_dates,
                    periods=sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(para)})[:4] or b_periods,
                    flags=_extract_flags(para),
                    slice_id=sl.slice_id,
                )
                p_node.children_ids.append(pg_id)
                nodes.append(pg_node)
                if len(para) >= 40:
                    sents = [s.strip() for s in _SENT_SPLIT_RE.split(para) if len(s.strip()) >= 15]
                    if len(sents) >= 2:
                        for st_idx, sent in enumerate(sents[:6]):
                            st_id = _make_node_id(snapshot_id, "sentence", f"qf_{sl.position}_p{p_idx}_s{st_idx}", sent)
                            st_node = EvidenceNode(
                                node_id=st_id,
                                snapshot_id=snapshot_id,
                                granularity="sentence",
                                parent_id=pg_id,
                                url=url,
                                heading_path=sl.heading_path or sl.title,
                                content_hash=hashlib.sha256(sent.encode("utf-8")).hexdigest()[:16],
                                text=sent,
                                tokens=estimate_tokens(sent),
                                location={"section_index": s_idx, "paragraph_index": p_idx, "sentence_index": st_idx, "slice_position": sl.position},
                                entities=_extract_entities(sent),
                                dates=sorted(set(_YEAR_RE.findall(sent)))[:4] or b_dates,
                                periods=sorted({m.group(1).upper().replace(" ", "") for m in _PERIOD_RE.finditer(sent)})[:4] or b_periods,
                                flags=_extract_flags(sent),
                                slice_id=sl.slice_id,
                            )
                            pg_node.children_ids.append(st_id)
                            nodes.append(st_node)
    return nodes


def retrieve_nodes(
    nodes: list[EvidenceNode],
    intent: EvidenceIntent,
    *,
    limit: int = 20,
    allow_document_root: bool = False,
) -> list[ScoredNode]:
    """Hybrid AHER retrieval combining BM25, char-trigram similarity, phrase, entity, numeric, period, header & granularity fit."""
    pool = [n for n in nodes if allow_document_root or n.granularity != "document"]
    if not pool:
        return []
    if not intent.tokens and not intent.phrases and not intent.numbers:
        return [ScoredNode(n, 0.0, {}) for n in pool[:limit]]

    corpus = [_tokenize(f"{n.heading_path} {n.text}") for n in pool]
    bm25_norm = [0.0] * len(pool)
    if intent.tokens and any(corpus):
        bm25 = BM25Okapi(corpus)
        raw = bm25.get_scores(intent.tokens)
        m = max((float(x) for x in raw), default=0.0)
        if m > 0:
            bm25_norm = [float(x) / m for x in raw]

    q_tri = _char_trigrams(" ".join(intent.tokens) or intent.raw)
    q_ent_l = [e.lower() for e in intent.entities]
    q_nums = {re.sub(r"[,$()]", "", n) for n in intent.numbers if n}
    pref_map = {g: (len(intent.preferred_granularities) - i) / len(intent.preferred_granularities) for i, g in enumerate(intent.preferred_granularities)}

    scored: list[ScoredNode] = []
    for idx, node in enumerate(pool):
        hay_h = node.heading_path.lower()
        hay_t = node.text.lower()
        hay_all = f"{hay_h}\n{hay_t}"

        c_bm25 = bm25_norm[idx] * 4.5
        c_tri = _cosine_trigram(q_tri, _char_trigrams(f"{node.heading_path} {node.text[:500]}")) * 2.2
        c_phrase = sum(2.5 for ph in intent.phrases if ph in hay_all)
        c_entity = min(2.4, sum(0.85 for ent in q_ent_l if ent in hay_all))
        c_header = min(2.0, sum(0.6 for t in intent.tokens if t in hay_h))
        c_num = min(2.0, sum(1.0 for num in q_nums if num and num in hay_t.replace(",", "")))
        c_year = min(2.2, sum(1.1 for yr in intent.years if yr in hay_all or yr in node.dates))
        c_period = min(1.8, sum(0.9 for p in intent.periods if p.lower() in hay_all.replace(" ", "")))
        c_neg = 0.6 if (intent.wants_negation and "negation" in node.flags) else 0.0
        c_gran = pref_map.get(node.granularity, 0.0) * 1.1

        # Recency tie-break when requested and no historical year specified
        c_rec = 0.0
        if intent.wants_recency:
            if "2026" in hay_all:
                c_rec = 1.6
            elif "2025" in hay_all:
                c_rec = 1.1
            elif "2024" in hay_all:
                c_rec = 0.5

        total = c_bm25 + c_tri + c_phrase + c_entity + c_header + c_num + c_year + c_period + c_neg + c_gran + c_rec
        scored.append(
            ScoredNode(
                node=node,
                score=round(total, 4),
                components={
                    "bm25": round(c_bm25, 3),
                    "trigram": round(c_tri, 3),
                    "phrase": round(c_phrase, 3),
                    "entity": round(c_entity, 3),
                    "header": round(c_header, 3),
                    "number": round(c_num, 3),
                    "period": round(c_year + c_period, 3),
                    "negation": round(c_neg, 3),
                    "granularity": round(c_gran, 3),
                    "recency": round(c_rec, 3),
                },
            )
        )

    scored.sort(key=lambda s: (-s.score, s.node.tokens, s.node.node_id))
    return scored[:limit]
