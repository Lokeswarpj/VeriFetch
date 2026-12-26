"""Deterministic query intent analyzer (entity, period, version, role, freshness)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_STOP = {
    "the", "a", "an", "is", "are", "was", "were", "in", "on", "at", "of", "to", "for",
    "and", "or", "by", "as", "with", "that", "this", "from", "it", "be", "what", "which",
    "who", "how", "when", "where", "does", "did", "do", "give", "use", "only", "not",
    "per", "about", "find",
}
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_VERSION_RE = re.compile(r"\b(v?\d+(?:\.\d+){0,2}|lts|stable|beta|alpha|rc\d*)\b", re.I)
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.I)
_LATEST_RE = re.compile(r"\b(latest|current|newest|today|now|recent|upcoming|active|live)\b", re.I)

ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "finance": (
        "pricing", "price", "cost", "fee", "charge", "billing", "plan", "free tier",
        "allowance", "monthly", "annual", "revenue", "assets", "10-k", "balance sheet",
        "goodwill", "budget", "invoice", "quota",
    ),
    "engineering": (
        "docs", "documentation", "api", "reference", "limits", "memory", "cpu", "timeout",
        "architecture", "spec", "rfc", "sdk", "cli", "manual", "benchmark", "latency",
        "configuration", "vcpu", "gib", "mb",
    ),
    "security": (
        "security", "isolation", "sandbox", "encryption", "kms", "key", "vulnerability",
        "cve", "patch", "advisory", "compliance", "soc2", "auth", "permission", "tenant",
        "boundary", "v8", "zero-trust", "audit",
    ),
}


@dataclass(frozen=True)
class QueryIntent:
    raw: str
    tokens: list[str]
    phrases: list[str]
    years: list[int]
    versions: list[str]
    direct_urls: list[str]
    role_key: str | None
    role_terms: tuple[str, ...]
    wants_latest: bool
    is_historical: bool
    metadata_flags: dict[str, bool] = field(default_factory=dict)


def analyze_query(query: str, role: str | None = None, *, current_year: int = 2026) -> QueryIntent:
    raw = (query or "").strip()
    phrases = [p.strip().lower() for p in re.findall(r'"([^"]+)"', raw) if len(p.strip()) >= 2]
    direct_urls = _URL_RE.findall(raw)
    tokens = [t for t in re.findall(r"[a-z0-9]{2,}", raw.lower()) if t not in _STOP]
    years = sorted({int(y) for y in _YEAR_RE.findall(raw)})
    versions = [v.lower() for v in _VERSION_RE.findall(raw) if not (len(v) == 4 and v.isdigit())]

    wants_latest = bool(_LATEST_RE.search(raw))
    is_historical = bool(years) and max(years) < current_year and not wants_latest

    role_key: str | None = None
    role_terms: tuple[str, ...] = ()
    if role and role.strip():
        rl = role.strip().lower()
        for canon, kws in ROLE_KEYWORDS.items():
            if canon in rl:
                role_key = canon
                role_terms = kws
                break
        if role_key is None:
            custom = tuple(t for t in re.findall(r"[a-z0-9]{3,}", rl) if t not in _STOP)
            role_key = rl
            role_terms = custom

    return QueryIntent(
        raw=raw,
        tokens=tokens,
        phrases=phrases,
        years=years,
        versions=versions,
        direct_urls=direct_urls,
        role_key=role_key,
        role_terms=role_terms,
        wants_latest=wants_latest,
        is_historical=is_historical,
        metadata_flags={
            "wants_table": bool(re.search(r"\b(table|comparison|registry|standings|balance sheet|medal)\b", raw, re.I)),
            "wants_filing": bool(re.search(r"\b(10-k|10-q|annual report|filing|sec|edgar|balance sheet)\b", raw, re.I)),
        },
    )
