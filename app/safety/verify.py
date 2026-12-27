"""Innovation 5 — Claim-Grounded Evidence Verification.

Distinguishes four outcomes (lowercase `.verdict` preserved for backward compatibility):
  - SUPPORTED ("supported")
  - CONTRADICTED ("contradicted")
  - INSUFFICIENT ("insufficient")
  - AMBIGUOUS ("ambiguous")

Deterministic checks cover:
  - Entity & lexical overlap + exact source-span extraction
  - Numerical scale normalization (thousands vs millions vs billions vs trillions)
  - Currency & percentage-vs-percentage-point traps
  - Financial metric qualifier mismatches (current vs total assets, net vs gross, etc.)
  - Fiscal year vs calendar year ambiguity/mismatch
  - Bound qualifiers ("up to", "at least", "at most", "approximately") vs exact claims
  - Sign/polarity mismatches (parenthetical negatives "(47.8)" / losses vs gains)
  - Negation & contextual contradiction cues in adjacent text
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SUPPORTED = "supported"
CONTRADICTED = "contradicted"
INSUFFICIENT = "insufficient"
AMBIGUOUS = "ambiguous"

_SCALED_NUM_RE = re.compile(
    r"(?P<sign>[-−+])?\$?\s*(?P<paren_open>\()?(?P<num>\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)(?P<paren_close>\))?\s*"
    r"(?P<unit>trillions?|billions?|millions?|thousands?|percentage\s+points?|basis\s+points?|bps|pp|percent|%)?",
    re.I,
)
_NEG_RE = re.compile(
    r"\b(not|no|never|neither|nor|except|unless|excluded?|excluding|without|denied|rejected|"
    r"false|untrue|suspended|repealed|recalled|overruled|reversed)\b",
    re.I,
)
_CONTRAST_RE = re.compile(r"\b(however|although|whereas|contrary\s+to|in\s+fact|actually|instead)\b", re.I)
_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")
_FY_YEAR_RE = re.compile(r"\bFY\s*(1[89]\d{2}|20\d{2})\b", re.I)
_BOUND_RE = re.compile(r"\b(up\s+to|at\s+most|at\s+least|no\s+more\s+than|more\s+than|less\s+than|approximately|approx\.?|roughly|about)\b", re.I)
_LOSS_RE = re.compile(r"\b(loss|deficit|decrease|decline|fell|drop(?:ped)?|negative)\b", re.I)
_GAIN_RE = re.compile(r"\b(gain|profit|surplus|increase|rose|grew|positive)\b", re.I)
_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "in", "on", "at", "of", "to", "for",
    "and", "or", "by", "as", "with", "that", "this", "from", "it", "be", "has", "have",
}

_SCALE_MULT = {
    "thousand": 1e3, "thousands": 1e3,
    "million": 1e6, "millions": 1e6,
    "billion": 1e9, "billions": 1e9,
    "trillion": 1e12, "trillions": 1e12,
}

# Mutually exclusive qualifier pairs — claiming one when evidence specifies only the other
_EXCLUSIVE_QUALIFIER_PAIRS: list[tuple[str, str, re.Pattern[str], re.Pattern[str]]] = [
    ("current assets", "total assets", re.compile(r"\bcurrent\s+assets\b", re.I), re.compile(r"\btotal\s+assets\b", re.I)),
    ("net", "gross", re.compile(r"\bnet\b", re.I), re.compile(r"\bgross\b", re.I)),
    ("operating income", "net income", re.compile(r"\boperating\s+income\b", re.I), re.compile(r"\bnet\s+income\b", re.I)),
    ("short-term", "long-term", re.compile(r"\bshort[- ]term\b", re.I), re.compile(r"\blong[- ]term\b", re.I)),
    ("diluted", "basic", re.compile(r"\bdiluted\b", re.I), re.compile(r"\bbasic\b", re.I)),
    ("unrestricted", "restricted", re.compile(r"\bunrestricted\b", re.I), re.compile(r"\brestricted\b", re.I)),
]


@dataclass(frozen=True)
class ScaledNumber:
    raw: str
    value: float  # signed value
    scaled_value: float  # multiplied by scale when explicit
    scale_label: str  # "" | "thousands" | "millions" | "billions" | "percent" | "pp" | "bps"


@dataclass(frozen=True)
class VerificationResult:
    verdict: str  # "supported" | "contradicted" | "insufficient" | "ambiguous"
    entity_overlap: float
    number_match: bool | None
    date_match: bool | None
    negation_mismatch: bool
    reason: str
    unit_match: bool | None = None
    qualifier_match: bool | None = None
    scale_mismatch: bool = False
    bound_mismatch: bool = False
    matched_span: str = ""
    contradicting_span: str = ""

    @property
    def verdict_upper(self) -> str:
        return self.verdict.upper()


def _parse_scaled_numbers(text: str) -> list[ScaledNumber]:
    out: list[ScaledNumber] = []
    for m in _SCALED_NUM_RE.finditer(text or ""):
        num_s = m.group("num").replace(",", "")
        # Skip standalone 4-digit years (1800-2099) without units or parens
        if re.fullmatch(r"(?:1[89]|20)\d{2}", num_s) and not m.group("unit") and not m.group("paren_open"):
            continue
        try:
            val = float(num_s)
        except ValueError:
            continue
        is_neg = (m.group("sign") in {"-", "−"}) or (bool(m.group("paren_open")) and bool(m.group("paren_close")))
        if is_neg:
            val = -val
        u_raw = (m.group("unit") or "").lower().strip()
        scale_lbl = ""
        scaled = val
        if u_raw in _SCALE_MULT:
            scale_lbl = u_raw.rstrip("s") + "s"
            scaled = val * _SCALE_MULT[u_raw]
        elif u_raw in {"%", "percent"}:
            scale_lbl = "percent"
        elif "percentage point" in u_raw or u_raw == "pp":
            scale_lbl = "pp"
        elif "basis point" in u_raw or u_raw == "bps":
            scale_lbl = "bps"
            scaled = val / 100.0  # bps -> percentage points
        out.append(ScaledNumber(raw=m.group(0).strip(), value=val, scaled_value=scaled, scale_label=scale_lbl))
    return out


def _content_tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{2,}", text.lower()) if w not in _STOP}


def _best_sentence_span(claim_toks: set[str], evidence: str) -> str:
    sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", evidence or "") if s.strip()]
    if not sents:
        return (evidence or "")[:200]
    best = sents[0]
    best_ov = -1
    for s in sents:
        ov = len(claim_toks & _content_tokens(s))
        if ov > best_ov:
            best_ov = ov
            best = s
    return best[:280]


def _numbers_match_with_scale(
    c_nums: list[ScaledNumber],
    e_nums: list[ScaledNumber],
    evidence_text: str,
) -> tuple[bool, bool, bool]:
    """Return (number_match, scale_mismatch, unit_match)."""
    if not c_nums:
        return True, False, True
    # Detect document/table-level scale note (e.g. "in millions") when individual cells omit it
    ev_doc_scale = ""
    doc_sm = re.search(r"\bin\s+(thousands|millions|billions|trillions)\b", evidence_text, re.I)
    if doc_sm:
        ev_doc_scale = doc_sm.group(1).lower().rstrip("s") + "s"

    scale_mismatch = False
    unit_match = True
    for cn in c_nums:
        matched_this = False
        for en in e_nums:
            # Handle % vs percentage points trap explicitly
            if {cn.scale_label, en.scale_label} == {"percent", "pp"} and abs(cn.value - en.value) < 0.01:
                unit_match = False
                return False, False, False
            # Handle bps vs pp conversion (e.g. 500 bps == 5 pp)
            if (cn.scale_label == "bps" and en.scale_label == "pp") or (cn.scale_label == "pp" and en.scale_label == "bps"):
                if abs(cn.scaled_value - en.scaled_value) < 0.01:
                    matched_this = True
                    break
            # Compare explicit scales (e.g. 3.8 billion == 3,800 million)
            c_scale = cn.scale_label
            e_scale = en.scale_label or (ev_doc_scale if en.scale_label == "" else "")
            if c_scale in _SCALE_MULT and e_scale in _SCALE_MULT:
                c_abs = cn.value * _SCALE_MULT[c_scale]
                e_abs = en.value * _SCALE_MULT[e_scale]
                if abs(c_abs - e_abs) <= max(1.0, 0.005 * abs(e_abs)):
                    matched_this = True
                    break
                if abs(abs(cn.value) - abs(en.value)) <= 0.01 and c_scale != e_scale:
                    scale_mismatch = True
                    unit_match = False
            else:
                # Exact numeric & sign check (parenthetical negative != positive!)
                if abs(cn.value - en.value) <= 0.005:
                    matched_this = True
                    break
        if not matched_this:
            return False, scale_mismatch, unit_match
    return True, scale_mismatch, unit_match


def verify_claim_against_evidence(claim: str, evidence: str) -> VerificationResult:
    """Verify a claim against source evidence using deterministic entity, numeric, scale, unit, date, qualifier & polarity checks."""
    c_toks = _content_tokens(claim)
    e_toks = _content_tokens(evidence)
    overlap = len(c_toks & e_toks) / max(1, len(c_toks))
    span = _best_sentence_span(c_toks, evidence)

    c_nums = _parse_scaled_numbers(claim)
    e_nums = _parse_scaled_numbers(evidence)

    # Check years & FY-vs-calendar distinction
    c_years = set(_YEAR_RE.findall(claim))
    e_years = set(_YEAR_RE.findall(evidence))
    c_fy = set(_FY_YEAR_RE.findall(claim))
    e_fy = set(_FY_YEAR_RE.findall(evidence))

    date_match: bool | None = None
    if c_years:
        date_match = c_years.issubset(e_years)

    # Check negation polarity & contextual contrast
    c_neg = bool(_NEG_RE.search(claim))
    e_neg = bool(_NEG_RE.search(evidence))
    neg_mismatch = c_neg != e_neg

    # Check loss vs gain polarity on numerical claims
    sign_word_mismatch = (bool(_LOSS_RE.search(claim)) and bool(_GAIN_RE.search(evidence)) and not bool(_LOSS_RE.search(evidence))) or (
        bool(_GAIN_RE.search(claim)) and bool(_LOSS_RE.search(evidence)) and not bool(_GAIN_RE.search(evidence))
    )

    if overlap < 0.35:
        return VerificationResult(
            INSUFFICIENT,
            round(overlap, 3),
            None if not c_nums else False,
            date_match,
            neg_mismatch,
            "Low lexical/entity overlap with evidence.",
            matched_span="",
        )

    # Numerical, scale & unit check
    num_match: bool | None = None
    scale_mismatch = False
    unit_match: bool | None = None
    if c_nums:
        num_match, scale_mismatch, unit_match = _numbers_match_with_scale(c_nums, e_nums, evidence)

    # Financial/semantic qualifier check (e.g. "current assets" vs "total assets", "net" vs "gross")
    qualifier_match: bool | None = None
    for lbl_a, lbl_b, pat_a, pat_b in _EXCLUSIVE_QUALIFIER_PAIRS:
        ca, cb = bool(pat_a.search(claim)), bool(pat_b.search(claim))
        ea, eb = bool(pat_a.search(evidence)), bool(pat_b.search(evidence))
        if ca and not cb and eb and not ea:
            qualifier_match = False
            return VerificationResult(
                CONTRADICTED, round(overlap, 3), num_match, date_match, neg_mismatch,
                f"Metric qualifier mismatch: claim refers to '{lbl_a}' while evidence refers to '{lbl_b}'.",
                unit_match=unit_match, qualifier_match=False, contradicting_span=span,
            )
        if cb and not ca and ea and not eb:
            qualifier_match = False
            return VerificationResult(
                CONTRADICTED, round(overlap, 3), num_match, date_match, neg_mismatch,
                f"Metric qualifier mismatch: claim refers to '{lbl_b}' while evidence refers to '{lbl_a}'.",
                unit_match=unit_match, qualifier_match=False, contradicting_span=span,
            )
    if qualifier_match is None:
        qualifier_match = True

    # Bound qualifier trap: evidence says "up to 100" / "at least 100" / "approximately 100" while claim asserts exact "100"
    ev_bound = _BOUND_RE.search(span)
    cl_bound = _BOUND_RE.search(claim)
    if c_nums and ev_bound and not cl_bound and num_match is True:
        return VerificationResult(
            AMBIGUOUS, round(overlap, 3), True, date_match, neg_mismatch,
            f"Bound qualifier mismatch: evidence states '{ev_bound.group(0)}' rather than an exact measured value.",
            unit_match=unit_match, qualifier_match=qualifier_match, bound_mismatch=True, matched_span=span,
        )

    # FY vs calendar year ambiguity when one side says FY2023 and the other only mentions calendar 2023
    if c_fy and not e_fy and date_match is True:
        return VerificationResult(
            AMBIGUOUS, round(overlap, 3), num_match, True, neg_mismatch,
            f"Fiscal vs calendar period ambiguity: claim specifies FY{next(iter(c_fy))}, evidence does not label fiscal year.",
            unit_match=unit_match, qualifier_match=qualifier_match, matched_span=span,
        )

    if num_match is False:
        if scale_mismatch:
            msg = "Numeric scale mismatch (e.g., thousands vs millions vs billions)."
        elif unit_match is False:
            msg = "Unit mismatch (e.g., percent vs percentage points)."
        else:
            msg = "Numeric value or sign in claim does not match evidence."
        return VerificationResult(
            CONTRADICTED, round(overlap, 3), False, date_match, neg_mismatch, msg,
            unit_match=unit_match, qualifier_match=qualifier_match,
            scale_mismatch=scale_mismatch, contradicting_span=span,
        )

    if date_match is False:
        return VerificationResult(
            CONTRADICTED, round(overlap, 3), num_match, False, neg_mismatch,
            "Year/date in claim does not match evidence.",
            unit_match=unit_match, qualifier_match=qualifier_match, contradicting_span=span,
        )

    if neg_mismatch or sign_word_mismatch:
        return VerificationResult(
            CONTRADICTED, round(overlap, 3), num_match, date_match, True,
            "Negation/qualifier or gain/loss polarity differs from evidence.",
            unit_match=unit_match, qualifier_match=qualifier_match, contradicting_span=span,
        )

    # Contextual contradiction warning: sentence matches keywords, but contrast marker flips meaning
    if _CONTRAST_RE.search(evidence) and re.search(r"\b(however|actually|instead)\b.{0,80}\b(not|no|lower|higher|false|different|only)\b", evidence, re.I):
        return VerificationResult(
            AMBIGUOUS, round(overlap, 3), num_match, date_match, neg_mismatch,
            "Evidence contains a contrasting qualifier clause that may alter or limit the claim.",
            unit_match=unit_match, qualifier_match=qualifier_match, matched_span=span,
        )

    return VerificationResult(
        SUPPORTED, round(overlap, 3), num_match, date_match, False,
        "Claim terms, numbers, scale, units, dates, and polarity match evidence.",
        unit_match=unit_match, qualifier_match=qualifier_match, matched_span=span,
    )
