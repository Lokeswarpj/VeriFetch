"""Deterministic claim verification helpers (entity, number, unit, date, negation)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_NUM_RE = re.compile(r"\(?-?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?|\(?-?\d+(?:\.\d+)?\)?")
_NEG_RE = re.compile(r"\b(not|no|never|neither|nor|except|unless|excluded?|without|denied|rejected|false|untrue|suspended|repealed|recalled)\b", re.I)
_YEAR_RE = re.compile(r"(?<!\d)(1[89]\d{2}|20\d{2})(?!\d)")
_STOP = {"the", "a", "an", "is", "are", "was", "were", "in", "on", "at", "of", "to", "for", "and", "or", "by", "as", "with", "that", "this", "from", "it", "be"}


@dataclass(frozen=True)
class VerificationResult:
    verdict: str  # supported | contradicted | insufficient
    entity_overlap: float
    number_match: bool | None
    date_match: bool | None
    negation_mismatch: bool
    reason: str


def _normalize_number(token: str) -> str:
    t = token.strip().replace(",", "")
    if t.startswith("(") and t.endswith(")"):
        t = "-" + t[1:-1]
    try:
        val = float(t)
        return str(int(val)) if val.is_integer() else f"{val:.4f}".rstrip("0").rstrip(".")
    except ValueError:
        return t


def _content_tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{2,}", text.lower()) if w not in _STOP}


def verify_claim_against_evidence(claim: str, evidence: str) -> VerificationResult:
    c_toks = _content_tokens(claim)
    e_toks = _content_tokens(evidence)
    overlap = len(c_toks & e_toks) / max(1, len(c_toks))

    c_nums = {_normalize_number(n) for n in _NUM_RE.findall(claim) if not re.fullmatch(r"\d{4}", n.strip("(),"))}
    e_nums = {_normalize_number(n) for n in _NUM_RE.findall(evidence) if not re.fullmatch(r"\d{4}", n.strip("(),"))}
    num_match: bool | None = None
    if c_nums:
        num_match = c_nums.issubset(e_nums)

    c_years = set(_YEAR_RE.findall(claim))
    e_years = set(_YEAR_RE.findall(evidence))
    date_match: bool | None = None
    if c_years:
        date_match = c_years.issubset(e_years)

    c_neg = bool(_NEG_RE.search(claim))
    e_neg = bool(_NEG_RE.search(evidence))
    neg_mismatch = c_neg != e_neg

    if overlap < 0.35:
        return VerificationResult("insufficient", round(overlap, 3), num_match, date_match, neg_mismatch, "Low lexical/entity overlap with evidence.")
    if num_match is False:
        return VerificationResult("contradicted", round(overlap, 3), False, date_match, neg_mismatch, "Numeric value in claim does not match evidence.")
    if date_match is False:
        return VerificationResult("contradicted", round(overlap, 3), num_match, False, neg_mismatch, "Year/date in claim does not match evidence.")
    if neg_mismatch:
        return VerificationResult("contradicted", round(overlap, 3), num_match, date_match, True, "Negation/qualifier polarity differs from evidence.")
    return VerificationResult("supported", round(overlap, 3), num_match, date_match, False, "Claim terms, numbers, dates, and polarity match evidence.")
