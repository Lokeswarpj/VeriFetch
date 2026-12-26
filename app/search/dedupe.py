"""Canonical URL deduplication and near-duplicate clustering."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.retrieval.url_policy import canonicalize_url


@dataclass
class Candidate:
    url: str
    title: str
    snippet: str
    date: str | None = None
    provider: str = "unknown"
    raw_rank: int = 0
    authority_hint: float = 0.0
    original_score: float = 0.0


def _shingles(text: str, k: int = 3) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    if len(words) < k:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i : i + k]) for i in range(len(words) - k + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def deduplicate_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """Deduplicate by canonical URL while retaining the richest snippet/date/authority."""
    by_url: dict[str, Candidate] = {}
    for cand in candidates:
        canon = canonicalize_url(cand.url)
        existing = by_url.get(canon)
        if existing is None:
            cand.url = canon
            by_url[canon] = cand
            continue
        if len(cand.snippet) > len(existing.snippet):
            existing.snippet = cand.snippet
        if not existing.date and cand.date:
            existing.date = cand.date
        if not existing.title and cand.title:
            existing.title = cand.title
        existing.authority_hint = max(existing.authority_hint, cand.authority_hint)
        existing.raw_rank = min(existing.raw_rank, cand.raw_rank)

    # Mark near-duplicate snippets (keep higher authority/earlier rank)
    ordered = sorted(by_url.values(), key=lambda c: (-c.authority_hint, c.raw_rank))
    kept: list[Candidate] = []
    seen_shingles: list[tuple[str, set[str]]] = []
    for cand in ordered:
        sh = _shingles(f"{cand.title} {cand.snippet}")
        dup = False
        if len(sh) >= 5:
            for prev_url, prev_sh in seen_shingles:
                if _jaccard(sh, prev_sh) >= 0.78 and prev_url != cand.url:
                    dup = True
                    break
        if not dup:
            kept.append(cand)
            if sh:
                seen_shingles.append((cand.url, sh))
    return kept
