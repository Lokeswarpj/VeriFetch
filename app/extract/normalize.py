"""Date parsing, normalization, and text cleaning utilities."""

from __future__ import annotations

import datetime as dt
import json
import re
from typing import Any

from bs4 import BeautifulSoup

_ISO_DATE_RE = re.compile(r"\b((?:19|20)\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")
_MONTH_MAP = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6,
    "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_DMY_RE = re.compile(
    r"\b([0-3]?\d)\s+(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+((?:19|20)\d{2})\b",
    re.I,
)
_MDY_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+([0-3]?\d),?\s+((?:19|20)\d{2})\b",
    re.I,
)


def parse_iso_date(text: str | None) -> str | None:
    """Extract a real calendar YYYY-MM-DD date from a string, or return None. Never fabricates."""
    if not text:
        return None
    s = text.strip()
    m = _ISO_DATE_RE.search(s)
    if m:
        try:
            d = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return d.isoformat()
        except ValueError:
            pass
    m = _DMY_RE.search(s)
    if m:
        try:
            d = dt.date(int(m.group(3)), _MONTH_MAP[m.group(2).lower()], int(m.group(1)))
            return d.isoformat()
        except (ValueError, KeyError):
            pass
    m = _MDY_RE.search(s)
    if m:
        try:
            d = dt.date(int(m.group(3)), _MONTH_MAP[m.group(1).lower()], int(m.group(2)))
            return d.isoformat()
        except (ValueError, KeyError):
            pass
    # Handle PDF metadata format D:YYYYMMDD...
    mpdf = re.match(r"^D:(\d{4})(\d{2})(\d{2})", s)
    if mpdf:
        try:
            return dt.date(int(mpdf.group(1)), int(mpdf.group(2)), int(mpdf.group(3))).isoformat()
        except ValueError:
            pass
    return None


def extract_document_date(soup: BeautifulSoup) -> str | None:
    """Extract verified document date from JSON-LD, meta tags, or <time> elements."""
    # 1. JSON-LD
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.I)}):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        candidates = _collect_jsonld_dates(data)
        for key in ("dateModified", "datePublished", "dateCreated", "releaseDate"):
            if key in candidates:
                parsed = parse_iso_date(candidates[key])
                if parsed:
                    return parsed

    # 2. Standard meta tags (prefer modified/updated/published)
    meta_keys = [
        ("property", "article:modified_time"),
        ("property", "article:published_time"),
        ("name", "last-modified"),
        ("name", "dcterms.modified"),
        ("name", "dcterms.date"),
        ("name", "dc.date"),
        ("name", "date"),
        ("name", "pubdate"),
        ("name", "publish_date"),
        ("itemprop", "dateModified"),
        ("itemprop", "datePublished"),
    ]
    for attr, key in meta_keys:
        tag = soup.find("meta", attrs={attr: re.compile(f"^{re.escape(key)}$", re.I)})
        if tag and tag.get("content"):
            parsed = parse_iso_date(str(tag["content"]))
            if parsed:
                return parsed

    # 3. <time datetime="...">
    for t in soup.find_all("time", limit=5):
        val = t.get("datetime") or t.get_text(" ", strip=True)
        parsed = parse_iso_date(str(val))
        if parsed:
            return parsed

    return None


def _collect_jsonld_dates(obj: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in {"dateModified", "datePublished", "dateCreated", "releaseDate"} and isinstance(v, str):
                out.setdefault(k, v)
            else:
                nested = _collect_jsonld_dates(v)
                for nk, nv in nested.items():
                    out.setdefault(nk, nv)
    elif isinstance(obj, list):
        for item in obj:
            nested = _collect_jsonld_dates(item)
            for nk, nv in nested.items():
                out.setdefault(nk, nv)
    return out


def normalize_whitespace(text: str) -> str:
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    out: list[str] = []
    prev_blank = False
    for line in lines:
        if not line:
            if not prev_blank and out:
                out.append("")
            prev_blank = True
        else:
            out.append(line)
            prev_blank = False
    return "\n".join(out).strip()
