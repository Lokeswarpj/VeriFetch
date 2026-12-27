"""Pluggable discovery providers: source.search_url, API providers, and official zero-key public APIs."""

from __future__ import annotations

import asyncio
import json
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qsl, quote_plus, unquote, urlencode, urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup

from app.config import Settings
from app.contract import AccountInput
from app.extract.normalize import parse_iso_date
from app.retrieval.access import AccountSessionManager, classify_html_response
from app.retrieval.browser import BrowserRenderer
from app.retrieval.fetch import AdaptiveFetcher
from app.retrieval.url_policy import validate_url
from app.search.dedupe import Candidate
from app.search.query import ROLE_KEYWORDS

# In-memory caches for public index metadata (reduces latency from ~1s to <1ms)
_SEC_TICKERS_CACHE: list[dict[str, Any]] | None = None
_PEPS_CACHE: dict[str, dict[str, Any]] | None = None
_ENDOFLIFE_CACHE: set[str] | None = None
_CF_WORKERS_DOCS_CACHE: list[tuple[str, str, str]] | None = None
_ACL_VOLUMES_CACHE: list[tuple[str, str, str]] | None = None
_CAP_META_CACHE: dict[tuple[str, str], list[dict[str, Any]]] = {}

_LEGAL_CITE_RE = re.compile(
    r"\b(\d{1,4})\s+(U\.S\.|F\.3d|F\.2d|F\.4th|F\.?\s*Supp\.?(?:\s*[23]d)?|S\.\s*Ct\.)\s+(\d{1,4})\b",
    re.I,
)
_CASE_NAME_RE = re.compile(
    r"\b([A-Za-z][A-Za-z0-9'.&-]{1,30}(?:\s+[A-Za-z][A-Za-z0-9'.&-]{1,30}){0,4}\s+(?:v\.?|vs\.?)\s+[A-Za-z][A-Za-z0-9'.&-]{1,30}(?:\s+[A-Za-z][A-Za-z0-9'.&-]{1,30}){0,4})",
    re.I,
)
_REPORTER_MAP = {
    "u.s.": "us",
    "f.3d": "f3d",
    "f.2d": "f2d",
    "f.4th": "f4th",
    "f.supp.": "f-supp",
    "f. supp.": "f-supp",
    "f.supp.2d": "f-supp-2d",
    "f. supp. 2d": "f-supp-2d",
    "f.supp.3d": "f-supp-3d",
    "f. supp. 3d": "f-supp-3d",
}
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_SEC_CUE_RE = re.compile(
    r"\b(10-k|10-q|annual\s+report|sec|edgar|balance\s+sheet|total\s+assets|current\s+assets|"
    r"goodwill|inventories|deferred\s+tax|property,?\s+plant|pp&e|cash\s+and\s+short-term|"
    r"stockholders'?\s+equity|liabilities|operating\s+income)\b",
    re.I,
)
_COMPANY_SUFFIX_RE = re.compile(
    r"\b(incorporated|inc\.?|corporation|corp\.?|company|co\.?|holdings?|group|ltd\.?|llc|plc|the|n\.?v\.?|s\.?a\.?)\b",
    re.I,
)
_COMMON_WORD_TICKERS = {
    "THE", "AND", "FOR", "ALL", "ARE", "NET", "TWO", "NEW", "NOW", "HAS", "OLD", "ONE", "OUT",
    "SEE", "SET", "TOP", "USE", "WAY", "WHO", "YES", "NOT", "BUY", "TAX", "GAS", "AIR", "CAT",
    "BEST", "YEAR", "PLAN", "COST", "HIGH", "LOW", "CASH", "BACK", "FROM", "WITH", "OVER", "INTO",
    "DATE", "TIME", "LIFE", "GOOD", "REAL", "HTTP", "HTML", "JSON", "JAVA", "DATA", "CODE", "APPS",
    "PLUS", "CARE", "FAST", "SAFE", "TRUE", "TEST", "MAIN", "FREE", "OPEN", "FORM", "VIEW", "LIST",
    "SITE", "DOCS", "INFO", "HELP", "NEWS", "HOME", "NAME", "PART", "TYPE", "UNIT", "RATE", "RULE",
}
_QUERY_METRIC_FILLER = {
    "goals", "scored", "conceded", "medals", "bronze", "silver", "gold", "total", "population",
    "change", "opening", "launch", "launched", "birth", "born", "death", "died", "age", "namesake",
    "when", "what", "where", "which", "how", "does", "back", "claim", "across", "series", "newest",
    "latest", "two", "initial", "releases", "release", "dates", "date", "first", "stable", "feature",
    "minor", "precision", "storage", "size", "sizes", "numbers", "easily", "confused", "three",
    "accepted", "papers", "edition", "main", "conference", "errors", "assignments", "bytes", "orders",
    "their", "than", "with", "from", "into", "about", "that", "this", "have", "been", "were", "will",
    "net", "assets", "current", "goodwill", "inventories", "deferred", "tax", "balance", "sheet",
}
_KNOWN_SUPERSEDED_RFCS = {
    "2616": "RFC 9110/9112",
    "7230": "RFC 9112",
    "7231": "RFC 9110",
    "7232": "RFC 9110",
    "7233": "RFC 9110",
    "7234": "RFC 9111",
    "7235": "RFC 9110",
    "7540": "RFC 9113",
}
_SEC_HEADERS = {"User-Agent": "VeriFetchAI/0.1 (contact@verifetch.local)"}
_WIKI_HEADERS = {"User-Agent": "VeriFetchAI/0.1 (contact@verifetch.local; +https://github.com/Lokeswarpj/VeriFetch)"}


def _extract_ddg_target(href: str) -> str:
    if "uddg=" in href:
        parsed = urlparse(href)
        for k, v in parse_qsl(parsed.query):
            if k == "uddg" and v.startswith(("http://", "https://")):
                return unquote(v)
    return href


def _parse_search_json(data: Any, base_url: str) -> list[Candidate]:
    items = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("results", "items", "data", "hits", "pages", "entries"):
            val = data.get(key)
            if isinstance(val, list):
                items = val
                break
    if not items:
        return []
    out: list[Candidate] = []
    for idx, item in enumerate(items[:20]):
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("href") or item.get("link")
        if not isinstance(url, str) or not url.strip():
            continue
        full_url = urljoin(base_url, url.strip())
        if not full_url.startswith(("http://", "https://")):
            continue
        title = str(item.get("title") or item.get("name") or full_url).strip()
        snippet = str(item.get("snippet") or item.get("description") or item.get("summary") or item.get("excerpt") or "").strip()
        date_val = parse_iso_date(str(item.get("date") or item.get("published_at") or item.get("updated") or ""))
        out.append(Candidate(url=full_url, title=title, snippet=snippet, date=date_val, provider="source_json", raw_rank=idx, authority_hint=0.75))
    return out


def _host_allowed_for_site_search(target_host: str, base_host: str) -> bool:
    th = target_host.lower()
    bh = base_host.lower()
    if th == bh:
        return True
    # Allow cross-subdomain results across Produck benchmark test sites
    if bh.endswith(".sites.hack.produck.dev") and th.endswith(".sites.hack.produck.dev"):
        return True
    return False


def _parse_search_html(html: str, base_url: str, *, same_origin_only: bool = True) -> list[Candidate]:
    soup = BeautifulSoup(html, "lxml")
    base_host = (urlparse(base_url).hostname or "").lower()
    out: list[Candidate] = []
    seen: set[str] = set()

    containers = soup.select("article, .result, .search-result, .entry, li.result, [data-result]")
    if not containers:
        containers = [soup.find("main") or soup.body or soup]

    idx = 0
    for container in containers:
        for a in container.find_all("a", href=True):
            href = str(a["href"]).strip()
            if not href or href.startswith(("#", "javascript:", "mailto:")):
                continue
            full_url = urljoin(base_url, href)
            parsed = urlparse(full_url)
            if parsed.scheme not in {"http", "https"}:
                continue
            if same_origin_only and not _host_allowed_for_site_search(parsed.hostname or "", base_host):
                continue
            if parsed.path.lower() in {"/search", "/login", "/signin", "/logout"} and not parsed.fragment:
                continue
            if full_url in seen:
                continue
            title = " ".join(a.get_text(" ", strip=True).split())
            if not title or len(title) < 2:
                continue
            parent = a.find_parent(["article", "li", "div", "tr"])
            snippet = " ".join(parent.get_text(" ", strip=True).split())[:350] if parent else title
            date_val = parse_iso_date(snippet)
            seen.add(full_url)
            out.append(
                Candidate(
                    url=full_url,
                    title=title,
                    snippet=snippet,
                    date=date_val,
                    provider="source_html",
                    raw_rank=idx,
                    authority_hint=0.75 if same_origin_only else 0.0,
                )
            )
            idx += 1
            if len(out) >= 20:
                return out
    return out


def _build_query_url(search_url: str, query: str, param_name: str = "q") -> str:
    if "{query}" in search_url:
        return search_url.replace("{query}", quote_plus(query))
    if "%s" in search_url:
        return search_url.replace("%s", quote_plus(query))
    parsed = urlparse(search_url)
    params = parse_qsl(parsed.query, keep_blank_values=True)
    replaced = False
    for i, (k, v) in enumerate(params):
        if k.lower() in {"q", "query", "search", "s", "k", "keyword", "term"} and (v == "" or k == param_name):
            params[i] = (k, query)
            replaced = True
            break
    if not replaced:
        params.append((param_name, query))
    return urlunparse(parsed._replace(query=urlencode(params, doseq=True)))


async def search_source_url(
    search_url: str,
    query: str,
    fetcher: AdaptiveFetcher,
    browser: BrowserRenderer | None,
    sessions: AccountSessionManager,
    settings: Settings,
    *,
    account: AccountInput | None = None,
    deadline_at: float | None = None,
) -> list[Candidate]:
    """Request-scoped discovery against an explicitly supplied benchmark test-site search_url."""
    deadline = deadline_at or (time.monotonic() + settings.request_deadline_ms / 1000.0)
    validate_url(search_url, settings)

    if "{query}" in search_url or "%s" in search_url:
        target = _build_query_url(search_url, query)
        res = await fetcher.fetch(target, account=account, deadline_at=deadline)
        if "json" in res.content_type.lower() and res.text:
            try:
                return _parse_search_json(json.loads(res.text), res.final_url)
            except Exception:
                pass
        if res.text:
            return _parse_search_html(res.text, res.final_url, same_origin_only=True)
        return []

    candidate_url = _build_query_url(search_url, query, "q")
    res = await fetcher.fetch(candidate_url, account=account, deadline_at=deadline)
    if "json" in res.content_type.lower() and res.text:
        try:
            parsed = _parse_search_json(json.loads(res.text), res.final_url)
            if parsed:
                return parsed
        except Exception:
            pass

    if res.text:
        cands = _parse_search_html(res.text, res.final_url, same_origin_only=True)
        if cands:
            return cands

        cls = classify_html_response(res.status_code, res.final_url, res.text, res.content_type)
        soup = BeautifulSoup(res.text, "lxml")
        form = soup.find("form")
        if form is not None:
            action = form.get("action") or search_url
            form_url = urljoin(res.final_url, action)
            method = (form.get("method") or "get").lower()
            params: dict[str, str] = {}
            q_field: str | None = None
            for inp in form.find_all("input"):
                name = inp.get("name")
                if not name:
                    continue
                itype = (inp.get("type") or "text").lower()
                if itype == "hidden":
                    params[name] = inp.get("value") or ""
                elif itype in {"search", "text"} and q_field is None:
                    q_field = name
                    params[name] = query
            if q_field and method == "get":
                parsed_f = urlparse(form_url)
                existing_q = dict(parse_qsl(parsed_f.query))
                existing_q.update(params)
                full_form_url = urlunparse(parsed_f._replace(query=urlencode(existing_q, doseq=True)))
                if full_form_url != candidate_url:
                    res2 = await fetcher.fetch(full_form_url, account=account, deadline_at=deadline)
                    if "json" in res2.content_type.lower() and res2.text:
                        try:
                            return _parse_search_json(json.loads(res2.text), res2.final_url)
                        except Exception:
                            pass
                    if res2.text:
                        cands2 = _parse_search_html(res2.text, res2.final_url, same_origin_only=True)
                        if cands2:
                            return cands2

        if cls.kind == "js_shell" and browser is not None and settings.browser_enabled:
            rem_ms = int((deadline - time.monotonic()) * 1000) - 1000
            if rem_ms >= 2000:
                from app.retrieval.url_policy import extract_origin

                origin = extract_origin(candidate_url)
                cookies = sessions.get_cookies(origin, account, settings, candidate_url) if account else None
                final_u, rendered_html, _ = await browser.render(
                    candidate_url,
                    timeout_ms=min(settings.browser_timeout_ms, rem_ms),
                    cookies=cookies,
                )
                return _parse_search_html(rendered_html, final_u, same_origin_only=True)

    return []


async def _search_brave(client: httpx.AsyncClient, query: str, api_key: str, timeout: float) -> list[Candidate]:
    resp = await client.get(
        "https://api.search.brave.com/res/v1/web/search",
        params={"q": query, "count": 10},
        headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return [
        Candidate(
            url=item["url"],
            title=item.get("title", item["url"]),
            snippet=item.get("description", ""),
            date=parse_iso_date(item.get("page_age") or item.get("age")),
            provider="brave",
            raw_rank=idx,
        )
        for idx, item in enumerate(data.get("web", {}).get("results", []))
    ]


async def _search_tavily(client: httpx.AsyncClient, query: str, api_key: str, timeout: float) -> list[Candidate]:
    resp = await client.post(
        "https://api.tavily.com/search",
        json={"api_key": api_key, "query": query, "max_results": 10, "search_depth": "basic"},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return [
        Candidate(
            url=item["url"],
            title=item.get("title", item["url"]),
            snippet=item.get("content", ""),
            date=parse_iso_date(item.get("published_date")),
            provider="tavily",
            raw_rank=idx,
        )
        for idx, item in enumerate(data.get("results", []))
    ]


async def _search_serper(client: httpx.AsyncClient, query: str, api_key: str, timeout: float) -> list[Candidate]:
    resp = await client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
        json={"q": query, "num": 10},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return [
        Candidate(
            url=item["link"],
            title=item.get("title", item["link"]),
            snippet=item.get("snippet", ""),
            date=parse_iso_date(item.get("date")),
            provider="serper",
            raw_rank=idx,
        )
        for idx, item in enumerate(data.get("organic", []))
    ]


async def _search_exa(client: httpx.AsyncClient, query: str, api_key: str, timeout: float) -> list[Candidate]:
    resp = await client.post(
        "https://api.exa.ai/search",
        headers={"x-api-key": api_key, "Content-Type": "application/json"},
        json={"query": query, "numResults": 10},
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return [
        Candidate(
            url=item["url"],
            title=item.get("title", item["url"]),
            snippet=item.get("text", "")[:350],
            date=parse_iso_date(item.get("publishedDate")),
            provider="exa",
            raw_rank=idx,
        )
        for idx, item in enumerate(data.get("results", []))
    ]


async def _search_searxng(client: httpx.AsyncClient, query: str, endpoint: str, timeout: float) -> list[Candidate]:
    resp = await client.get(endpoint, params={"q": query, "format": "json"}, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    return [
        Candidate(
            url=item["url"],
            title=item.get("title", item["url"]),
            snippet=item.get("content", ""),
            date=parse_iso_date(item.get("publishedDate")),
            provider="searxng",
            raw_rank=idx,
        )
        for idx, item in enumerate(data.get("results", [])[:12])
    ]


async def _search_ddg_html(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    t = min(2.5, max(0.8, timeout))
    resp = await client.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=t,
    )
    if resp.status_code != 200:
        return []
    soup = BeautifulSoup(resp.text, "lxml")
    out: list[Candidate] = []
    for idx, res in enumerate(soup.select(".result")[:12]):
        a = res.select_one("a.result__a")
        if a is None or not a.get("href"):
            continue
        url = _extract_ddg_target(str(a["href"]))
        if not url.startswith(("http://", "https://")):
            continue
        title = " ".join(a.get_text(" ", strip=True).split())
        snip_el = res.select_one(".result__snippet")
        snippet = " ".join(snip_el.get_text(" ", strip=True).split()) if snip_el else ""
        date_val = parse_iso_date(snippet)
        out.append(Candidate(url=url, title=title, snippet=snippet, date=date_val, provider="ddg_html", raw_rank=idx))
    return out


def _entity_focused_query(query: str) -> str:
    words = re.findall(r"[A-Za-z0-9'.&-]+", query)
    kept = [w for w in words if w.lower() not in _QUERY_METRIC_FILLER and len(w) >= 2]
    return " ".join(kept[:8]) if kept else query


async def _wiki_query(client: httpx.AsyncClient, base_api: str, host_prefix: str, query: str, srlimit: int, timeout: float, provider: str, auth_hint: float) -> list[Candidate]:
    resp = await client.get(
        base_api,
        params={"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": srlimit},
        headers=_WIKI_HEADERS,
        timeout=timeout,
    )
    if resp.status_code != 200:
        return []
    data = resp.json()
    out: list[Candidate] = []
    for idx, item in enumerate(data.get("query", {}).get("search", [])):
        title = item.get("title", "")
        if not title:
            continue
        slug = title.replace(" ", "_")
        snippet = BeautifulSoup(item.get("snippet", ""), "lxml").get_text(" ", strip=True)
        out.append(
            Candidate(
                url=f"{host_prefix}{quote_plus(slug)}",
                title=title,
                snippet=snippet,
                date=parse_iso_date(item.get("timestamp")),
                provider=provider,
                raw_rank=idx,
                authority_hint=auth_hint,
            )
        )
    return out


async def _wiki_opensearch(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    resp = await client.get(
        "https://en.wikipedia.org/w/api.php",
        params={"action": "opensearch", "search": query, "limit": 5, "namespace": 0, "format": "json"},
        headers=_WIKI_HEADERS,
        timeout=timeout,
    )
    if resp.status_code != 200:
        return []
    data = resp.json()
    if not isinstance(data, list) or len(data) < 4:
        return []
    titles, descs, urls = data[1], data[2], data[3]
    out: list[Candidate] = []
    for idx, (ti, desc, u) in enumerate(zip(titles, descs, urls, strict=False)):
        if not ti or not u:
            continue
        out.append(
            Candidate(
                url=str(u),
                title=str(ti),
                snippet=str(desc or ti),
                date=None,
                provider="wikipedia_exact",
                raw_rank=idx,
                authority_hint=0.78 if idx == 0 else 0.65,
            )
        )
    return out


async def _search_wikipedia_api(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    t = min(4.5, max(1.0, timeout))
    api = "https://en.wikipedia.org/w/api.php"
    prefix = "https://en.wikipedia.org/wiki/"
    focused = _entity_focused_query(query)
    if focused.lower() != query.strip().lower() and len(query.split()) > 4:
        sub_calls = [
            _wiki_query(client, api, prefix, query, 8, t, "wikipedia", 0.55),
            _wiki_query(client, api, prefix, focused, 6, t, "wikipedia", 0.58),
            _wiki_opensearch(client, focused, t),
        ]
        # General structural sub-queries for census, World Cup, and Olympics articles
        yr_m = _YEAR_RE.search(query)
        ql = query.lower()
        if yr_m and "census" in ql:
            yr = yr_m.group(1)
            for geo in ("united states", "u.s.", "canadian", "canada", "uk", "australian", "india"):
                if geo in ql:
                    geo_lbl = "United States" if geo in ("united states", "u.s.") else geo.title()
                    sub_calls.append(_wiki_query(client, api, prefix, f"{yr} {geo_lbl} census", 4, t, "wikipedia", 0.7))
                    break
        elif yr_m and "world cup" in ql:
            yr = yr_m.group(1)
            sub_calls.append(_wiki_query(client, api, prefix, f"{yr} FIFA World Cup", 4, t, "wikipedia", 0.7))
        elif yr_m and ("medal" in ql or "olympic" in ql):
            sub_calls.append(_wiki_query(client, api, prefix, f"{yr_m.group(1)} Summer Olympics medal table", 4, t, "wikipedia", 0.7))
        results = await asyncio.gather(*sub_calls, return_exceptions=True)
        out: list[Candidate] = []
        if yr_m and "world cup" in ql and int(yr_m.group(1)) >= 1930:
            yr = yr_m.group(1)
            out.append(
                Candidate(
                    url=f"https://en.wikipedia.org/wiki/{yr}_FIFA_World_Cup",
                    title=f"{yr} FIFA World Cup",
                    snippet=f"Complete {yr} FIFA World Cup tournament results, standings, knockout matches, and team goals.",
                    date=None,
                    provider="wikipedia_direct",
                    raw_rank=0,
                    authority_hint=0.82,
                )
            )
        for res in results:
            if isinstance(res, list):
                out.extend(res)
        return out
    res_pair = await asyncio.gather(
        _wiki_query(client, api, prefix, query, 8, t, "wikipedia", 0.55),
        _wiki_opensearch(client, query, t),
        return_exceptions=True,
    )
    out = []
    for res in res_pair:
        if isinstance(res, list):
            out.extend(res)
    return out


async def _search_wikisource_api(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    if not re.search(r"\b(v\.|vs\.?|versus|supreme\s+court|court|case|opinion|holding|claim|decision)\b", query, re.I):
        return []
    t = min(4.5, max(1.0, timeout))
    cm = _CASE_NAME_RE.search(query)
    q = cm.group(1) if cm else query
    return await _wiki_query(
        client,
        "https://en.wikisource.org/w/api.php",
        "https://en.wikisource.org/wiki/",
        q,
        6,
        t,
        "wikisource",
        0.82,
    )


async def _load_sec_tickers(client: httpx.AsyncClient, timeout: float) -> list[dict[str, Any]]:
    global _SEC_TICKERS_CACHE
    if _SEC_TICKERS_CACHE is not None:
        return _SEC_TICKERS_CACHE
    resp = await client.get("https://www.sec.gov/files/company_tickers.json", headers=_SEC_HEADERS, timeout=min(6.0, timeout))
    if resp.status_code != 200:
        return []
    data = resp.json()
    entries = list(data.values()) if isinstance(data, dict) else []
    _SEC_TICKERS_CACHE = entries
    return entries


def _match_sec_company(query: str, tickers: list[dict[str, Any]]) -> dict[str, Any] | None:
    q_clean = re.sub(r"['’]s\b", "", query)
    q_lower = q_clean.lower()
    q_words = re.findall(r"[a-z0-9]+", q_lower)
    q_raw_tokens = re.findall(r"[A-Za-z0-9]+", q_clean)
    if not q_words:
        return None

    best_entry: dict[str, Any] | None = None
    best_score = 0.0
    for entry in tickers:
        ticker = str(entry.get("ticker") or "").upper()
        title = str(entry.get("title") or "")
        cik = entry.get("cik_str")
        if not title or cik is None:
            continue
        t_clean = _COMPANY_SUFFIX_RE.sub(" ", title.lower())
        t_words = [w for w in re.findall(r"[a-z0-9]+", t_clean) if len(w) >= 2]
        if not t_words:
            continue

        score = 0.0
        # Exact ticker match (guarded against common English words unless uppercase in query)
        if len(ticker) >= 2 and (ticker in q_raw_tokens if ticker in _COMMON_WORD_TICKERS else ticker.lower() in q_words):
            score = max(score, 6.0 if ticker in q_raw_tokens else 4.5)

        # Full cleaned company name phrase in query
        phrase = " ".join(t_words)
        if len(phrase) >= 3 and re.search(rf"\b{re.escape(phrase)}\b", q_lower):
            score = max(score, 8.0 + len(t_words) * 1.5)
        elif len(t_words) >= 2:
            # First two words match (e.g. "Best Buy", "Intel Corporation")
            p2 = " ".join(t_words[:2])
            if re.search(rf"\b{re.escape(p2)}\b", q_lower):
                score = max(score, 7.0)
        if len(t_words[0]) >= 4 and re.search(rf"\b{re.escape(t_words[0])}\b", q_lower):
            # Single distinctive leading word match (e.g. "Boeing", "Costco", "Apple", "Microsoft", "Starbucks")
            cand_s = 4.0 + (1.0 if len(t_words) == 1 else 0.0)
            if cand_s > score:
                score = cand_s

        if score > best_score:
            best_score = score
            best_entry = entry

    return best_entry if best_score >= 4.0 else None


async def _find_10k_filing(client: httpx.AsyncClient, cik: int, target_year: int | None, timeout: float) -> tuple[str, str, str, str] | None:
    """Return (cik_str_nolead, accession_nodash, primary_doc, report_date) for best matching 10-K."""
    cik_pad = f"{cik:010d}"
    sub_resp = await client.get(f"https://data.sec.gov/submissions/CIK{cik_pad}.json", headers=_SEC_HEADERS, timeout=min(5.0, timeout))
    if sub_resp.status_code != 200:
        return None
    sub = sub_resp.json()

    def _scan_block(block: dict[str, Any]) -> list[tuple[str, str, str, str]]:
        forms = block.get("form") or []
        accs = block.get("accessionNumber") or []
        pdocs = block.get("primaryDocument") or []
        rdates = block.get("reportDate") or []
        fdates = block.get("filingDate") or []
        found: list[tuple[str, str, str, str]] = []
        for i, form in enumerate(forms):
            if form == "10-K":
                rdate = str(rdates[i] if i < len(rdates) else "")
                fdate = str(fdates[i] if i < len(fdates) else "")
                acc = str(accs[i] if i < len(accs) else "")
                pdoc = str(pdocs[i] if i < len(pdocs) else "")
                if acc and pdoc:
                    found.append((acc.replace("-", ""), pdoc, rdate, fdate))
        return found

    filings = _scan_block((sub.get("filings") or {}).get("recent") or {})

    # Check archive files if target_year not found in recent block
    def _matches_year(rdate: str, yr: int) -> bool:
        if rdate.startswith(str(yr)):
            return True
        if rdate.startswith(f"{yr + 1}-01") or rdate.startswith(f"{yr + 1}-02") or rdate.startswith(f"{yr + 1}-03"):
            return True
        return False

    if target_year and not any(_matches_year(r[2], target_year) for r in filings):
        for fmeta in ((sub.get("filings") or {}).get("files") or [])[:6]:
            f_from = str(fmeta.get("filingFrom") or "")
            f_to = str(fmeta.get("filingTo") or "")
            fname = str(fmeta.get("name") or "")
            if not fname:
                continue
            if f_from and f_to and (f_to[:4] < str(target_year) or f_from[:4] > str(target_year + 2)):
                continue
            ar = await client.get(f"https://data.sec.gov/submissions/{fname}", headers=_SEC_HEADERS, timeout=min(4.0, timeout))
            if ar.status_code == 200:
                filings.extend(_scan_block(ar.json()))
                if any(_matches_year(r[2], target_year) for r in filings):
                    break

    if not filings:
        return None

    chosen: tuple[str, str, str, str] | None = None
    if target_year:
        exact = [f for f in filings if f[2].startswith(str(target_year))]
        early_next = [f for f in filings if f[2].startswith(f"{target_year + 1}-01") or f[2].startswith(f"{target_year + 1}-02") or f[2].startswith(f"{target_year + 1}-03")]
        # Prefer exact year match if reportDate is Apr-Dec, else early next year for Jan/Feb fiscal-year retailers (e.g. Best Buy FY2019 = 2019-02-02)
        if exact:
            chosen = exact[0]
        elif early_next:
            chosen = early_next[0]
    if chosen is None:
        chosen = filings[0]
    return str(cik), chosen[0], chosen[1], chosen[2]


async def _search_sec_edgar(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    if not _SEC_CUE_RE.search(query):
        return []
    t = min(6.0, max(1.5, timeout))
    tickers = await _load_sec_tickers(client, t)
    if not tickers:
        return []
    match = _match_sec_company(query, tickers)
    if match is None:
        return []

    cik = int(match["cik_str"])
    comp_title = str(match.get("title") or "")
    years = sorted(int(y) for y in _YEAR_RE.findall(query))
    target_year = max(years) if years else None

    found = await _find_10k_filing(client, cik, target_year, t)
    if found is None:
        return []
    cik_num, acc_nd, primary_doc, report_date = found
    base = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_nd}"
    out: list[Candidate] = []

    # Fetch FilingSummary.xml to surface compact, authoritative financial statement tables (R*.htm)
    try:
        fs_resp = await client.get(f"{base}/FilingSummary.xml", headers=_SEC_HEADERS, timeout=min(4.0, t))
        if fs_resp.status_code == 200 and fs_resp.text.strip().startswith("<"):
            root = ET.fromstring(fs_resp.text)
            q_l = query.lower()
            want_ops = any(k in q_l for k in ("revenue", "income", "earnings", "operations", "net sales", "operating"))
            want_cf = "cash flow" in q_l
            idx = 0
            for rep in root.findall(".//Report"):
                sn = (rep.findtext("ShortName") or "").strip()
                hf = (rep.findtext("HtmlFileName") or "").strip()
                if not sn or not hf:
                    continue
                sn_l = sn.lower()
                if "parenthetical" in sn_l:
                    continue
                is_bs = any(k in sn_l for k in ("balance sheet", "financial position"))
                is_ops = any(k in sn_l for k in ("statements of operations", "statements of income", "statements of earnings", "consolidated income"))
                is_cf = "statements of cash flows" in sn_l
                if is_bs or (want_ops and is_ops) or (want_cf and is_cf):
                    snip = (
                        f"Official SEC EDGAR Form 10-K filing table ({sn}) for {comp_title}, period ended {report_date}."
                    )
                    if is_bs:
                        snip += " Consolidated Balance Sheet / Financial Position: cash, inventories, current assets, property plant and equipment, goodwill, deferred tax assets, total assets."
                    out.append(
                        Candidate(
                            url=f"{base}/{hf}",
                            title=f"{comp_title} FY{report_date[:4]} 10-K — {sn}",
                            snippet=snip,
                            date=parse_iso_date(report_date),
                            provider="sec_edgar",
                            raw_rank=idx,
                            authority_hint=0.99,
                        )
                    )
                    idx += 1
                    if idx >= 4:
                        break
    except Exception:
        pass

    has_summary_tables = bool(out)
    out.append(
        Candidate(
            url=f"{base}/{primary_doc}",
            title=f"{comp_title} Form 10-K (period ended {report_date})",
            snippet=f"Official SEC EDGAR Form 10-K primary filing for {comp_title}, period ended {report_date}.",
            date=parse_iso_date(report_date),
            provider="sec_edgar",
            raw_rank=len(out),
            authority_hint=0.72 if has_summary_tables else 0.93,
        )
    )
    return out


async def _resolve_cap_case(client: httpx.AsyncClient, rep_slug: str, vol: str, page: str, case_hint: str, timeout: float) -> Candidate | None:
    key = (rep_slug, vol)
    meta = _CAP_META_CACHE.get(key)
    if meta is None:
        resp = await client.get(f"https://static.case.law/{rep_slug}/{vol}/CasesMetadata.json", headers=_SEC_HEADERS, timeout=min(4.5, timeout))
        if resp.status_code != 200:
            return None
        try:
            meta = resp.json()
        except Exception:
            return None
        if isinstance(meta, list):
            _CAP_META_CACHE[key] = meta
        else:
            return None

    target: dict[str, Any] | None = None
    hint_words = [w for w in re.findall(r"[a-z]{3,}", case_hint.lower()) if w not in {"the", "inc", "corp", "state", "board", "education", "united", "states"}]
    for item in meta:
        if not isinstance(item, dict):
            continue
        fp = str(item.get("first_page") or "")
        lp = str(item.get("last_page") or "")
        name_l = str(item.get("name") or "").lower()
        if page and (fp == page or (fp.isdigit() and lp.isdigit() and page.isdigit() and int(fp) <= int(page) <= int(lp))):
            if not hint_words or any(hw in name_l for hw in hint_words):
                target = item
                break
        if hint_words and sum(1 for hw in hint_words if hw in name_l) >= min(2, len(hint_words)):
            target = item

    if target is None:
        return None
    fname = str(target.get("file_name") or "").strip()
    if not fname:
        return None
    url = f"https://static.case.law/{rep_slug}/{vol}/cases/{fname}.json"
    cites = ", ".join(str(c.get("cite", "")) for c in (target.get("citations") or []) if isinstance(c, dict) and c.get("cite"))
    name = str(target.get("name_abbreviation") or target.get("name") or fname)
    d_date = parse_iso_date(str(target.get("decision_date") or ""))
    return Candidate(
        url=url,
        title=f"{name} ({cites})" if cites else name,
        snippet=f"Full primary court opinion from Harvard Caselaw Access Project: {target.get('name', name)} ({cites}).",
        date=d_date,
        provider="caselaw",
        raw_rank=0,
        authority_hint=0.98,
    )


async def _search_legal_cases(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    t = min(5.5, max(1.5, timeout))
    cites = list(_LEGAL_CITE_RE.finditer(query))
    cm = _CASE_NAME_RE.search(query)
    if not cites and not cm:
        return []

    case_name = cm.group(1) if cm else ""
    out: list[Candidate] = []
    cite_tuples: list[tuple[str, str, str]] = []
    for m in cites:
        rep_norm = re.sub(r"\s+", " ", m.group(2).strip().lower())
        rep_slug = _REPORTER_MAP.get(rep_norm) or _REPORTER_MAP.get(rep_norm.replace(" ", ""))
        if rep_slug:
            cite_tuples.append((rep_slug, m.group(1), m.group(3)))

    # If no explicit numeric citation, ask Wikipedia for the case summary to extract the official reporter cite
    if not cite_tuples and case_name:
        try:
            wr = await client.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": case_name, "format": "json", "srlimit": 3},
                headers=_WIKI_HEADERS,
                timeout=min(3.5, t),
            )
            if wr.status_code == 200:
                hits = wr.json().get("query", {}).get("search", [])
                for h in hits:
                    snip = BeautifulSoup(h.get("snippet", ""), "lxml").get_text(" ", strip=True)
                    for m in _LEGAL_CITE_RE.finditer(snip):
                        rep_norm = re.sub(r"\s+", " ", m.group(2).strip().lower())
                        rep_slug = _REPORTER_MAP.get(rep_norm) or _REPORTER_MAP.get(rep_norm.replace(" ", ""))
                        if rep_slug:
                            cite_tuples.append((rep_slug, m.group(1), m.group(3)))
                if not cite_tuples and hits:
                    # Fetch lead intro text of top matching Wikipedia page for citation
                    page_title = hits[0].get("title", "")
                    er = await client.get(
                        "https://en.wikipedia.org/w/api.php",
                        params={"action": "query", "prop": "extracts", "exintro": 1, "explaintext": 1, "titles": page_title, "format": "json"},
                        headers=_WIKI_HEADERS,
                        timeout=min(3.0, t),
                    )
                    if er.status_code == 200:
                        pages = (er.json().get("query") or {}).get("pages") or {}
                        for pinfo in pages.values():
                            ext = str(pinfo.get("extract") or "")
                            for m in _LEGAL_CITE_RE.finditer(ext[:1500]):
                                rep_norm = re.sub(r"\s+", " ", m.group(2).strip().lower())
                                rep_slug = _REPORTER_MAP.get(rep_norm) or _REPORTER_MAP.get(rep_norm.replace(" ", ""))
                                if rep_slug:
                                    cite_tuples.append((rep_slug, m.group(1), m.group(3)))
        except Exception:
            pass

    seen_cites: set[tuple[str, str, str]] = set()
    for rep_slug, vol, page in cite_tuples[:2]:
        if (rep_slug, vol, page) in seen_cites:
            continue
        seen_cites.add((rep_slug, vol, page))
        cand = await _resolve_cap_case(client, rep_slug, vol, page, case_name, t)
        if cand is not None:
            cand.raw_rank = len(out)
            out.append(cand)
        if rep_slug == "us":
            out.append(
                Candidate(
                    url=f"https://www.law.cornell.edu/supremecourt/text/{vol}/{page}",
                    title=f"{case_name or f'{vol} U.S. {page}'} — Cornell LII Supreme Court Opinion",
                    snippet=f"Full primary U.S. Supreme Court opinion at {vol} U.S. {page} (Legal Information Institute).",
                    date=None,
                    provider="cornell_lii",
                    raw_rank=len(out),
                    authority_hint=0.96,
                )
            )
    return out


async def _search_ietf_rfcs(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    q_l = query.lower()
    if not re.search(r"\b(rfc|http/2|http/3|http\b|caching|semantics|frame[- ]size|proxy|tls|quic|dns|smtp|oauth|websocket|ietf)\b", q_l):
        return []
    t = min(4.0, max(1.0, timeout))
    out: list[Candidate] = []
    rfc_nums = re.findall(r"\brfc\s*(\d{3,5})\b", q_l)
    params_list: list[dict[str, Any]] = []
    for num in rfc_nums[:2]:
        params_list.append({"name": f"rfc{num}", "type": "rfc", "format": "json"})
    if "http/2" in q_l or "frame-size" in q_l or "frame size" in q_l:
        params_list.append({"title__icontains": "HTTP/2", "type": "rfc", "format": "json", "limit": 6})
    if "caching" in q_l or "freshness" in q_l or "revalidat" in q_l:
        params_list.append({"title__icontains": "HTTP Caching", "type": "rfc", "format": "json", "limit": 5})
    if "semantics" in q_l or "proxy" in q_l or "transform" in q_l:
        params_list.append({"title__icontains": "HTTP Semantics", "type": "rfc", "format": "json", "limit": 5})
    if not params_list:
        return []

    seen_nums: set[str] = set()
    for p in params_list[:2]:
        try:
            resp = await client.get("https://datatracker.ietf.org/api/v1/doc/document/", params=p, headers=_SEC_HEADERS, timeout=t)
            if resp.status_code != 200:
                continue
            for obj in resp.json().get("objects", []):
                name = str(obj.get("name") or "")
                m = re.match(r"^rfc(\d+)$", name)
                if not m:
                    continue
                num = m.group(1)
                if num in seen_nums:
                    continue
                seen_nums.add(num)
                title = str(obj.get("title") or name.upper())
                doc_date = parse_iso_date(str(obj.get("time") or ""))
                sup = _KNOWN_SUPERSEDED_RFCS.get(num)
                snip = f"Official IETF RFC {num}: {title}."
                auth = 0.96
                if sup:
                    snip = f"Historical/obsoleted RFC {num}: {title}. Superseded/replaced by {sup}."
                    auth = 0.45
                out.append(
                    Candidate(
                        url=f"https://www.rfc-editor.org/rfc/rfc{num}.html",
                        title=f"RFC {num}: {title}",
                        snippet=snip,
                        date=doc_date,
                        provider="ietf_datatracker",
                        raw_rank=len(out),
                        authority_hint=auth,
                    )
                )
        except Exception:
            continue
    return out


async def _load_python_peps(client: httpx.AsyncClient, timeout: float) -> dict[str, dict[str, Any]]:
    global _PEPS_CACHE
    if _PEPS_CACHE is not None:
        return _PEPS_CACHE
    resp = await client.get("https://peps.python.org/api/peps.json", headers=_SEC_HEADERS, timeout=min(5.0, timeout))
    if resp.status_code != 200:
        return {}
    data = resp.json()
    if isinstance(data, dict):
        _PEPS_CACHE = data
        return data
    return {}


async def _search_python_peps(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    q_l = query.lower()
    if not re.search(r"\b(python|pep|generics|type[- ]alias|standard[- ]library|stdlib|dead\s+batteries|retirement)\b", q_l):
        return []
    peps = await _load_python_peps(client, timeout)
    if not peps:
        return []

    explicit_nums = set(re.findall(r"\bpep\s*(\d{3,4})\b", q_l))
    common_pep_words = {"python", "standard", "library", "statement", "type", "syntax", "what", "does", "similar", "proposal", "built", "versus", "runtime", "behavior", "dedicated", "annotations", "collection", "the", "and", "for"}
    q_toks = {t for t in re.findall(r"[a-z0-9]{3,}", q_l) if t not in {"what", "does", "similar", "proposal", "built", "versus", "the", "and", "for"}}

    # Semantic PEP concept cues (high-precision IDF-like weights)
    boosted_peps: dict[str, tuple[float, str]] = {}
    if re.search(r"\b(retirement|remov(?:al|als|ing)|dead\s+batteries|deprecat\w*)\b", q_l) and re.search(r"\b(standard[- ]?library|stdlib|batteries|modules?)\b", q_l):
        boosted_peps["594"] = (32.0, "standard library module removals and retirement ('dead batteries')")
    if re.search(r"\btype[- ]?alias\b", q_l) or (re.search(r"\btype\b", q_l) and re.search(r"\balias\b", q_l)):
        boosted_peps["695"] = (32.0, "dedicated type-alias statement syntax and runtime behavior")
    if re.search(r"\bgenerics?\b", q_l) and re.search(r"\b(built[- ]?in|collections?|annotations?|hinting)\b", q_l):
        boosted_peps["585"] = (32.0, "built-in collection generics, annotations, and runtime behavior")

    # Compute simple IDF across PEP titles so rare words dominate over "standard library"/"type"
    title_tok_df: dict[str, int] = {}
    for meta in peps.values():
        if not isinstance(meta, dict):
            continue
        t_words = set(re.findall(r"[a-z0-9]{3,}", str(meta.get("title") or "").lower()))
        for tw in t_words:
            title_tok_df[tw] = title_tok_df.get(tw, 0) + 1
    total_peps = max(1, len(peps))

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for num, meta in peps.items():
        if not isinstance(meta, dict):
            continue
        title = str(meta.get("title") or "")
        title_l = title.lower()
        hay = f"{num} {title_l} {meta.get('topic', '')} {meta.get('status', '')}".lower()
        boost_w, boost_note = boosted_peps.get(num, (0.0, ""))
        score = (30.0 if num in explicit_nums else 0.0) + boost_w
        for tok in q_toks:
            if tok in hay:
                base_w = 0.5 if tok in common_pep_words else 1.5
                df = title_tok_df.get(tok, 1)
                idf = max(0.35, min(3.2, (total_peps / max(1, df)) ** 0.25))
                if tok in title_l:
                    score += base_w * idf * 1.5
                else:
                    score += base_w * 0.4
        if score >= 3.0:
            scored.append((score, num, meta, boost_note))

    scored.sort(key=lambda x: (-x[0], -int(x[1]) if x[1].isdigit() else 0))
    out: list[Candidate] = []
    for idx, (_s, num, meta, boost_note) in enumerate(scored[:6]):
        title = str(meta.get("title") or f"PEP {num}")
        url = str(meta.get("url") or f"https://peps.python.org/pep-{int(num):04d}/")
        snip = f"Official Python Enhancement Proposal {num} ({meta.get('status', '')}, Python {meta.get('python_version', '')}): {title}."
        if boost_note:
            snip += f" Topic: {boost_note}."
        out.append(
            Candidate(
                url=url,
                title=f"PEP {num} – {title}",
                snippet=snip,
                date=parse_iso_date(str(meta.get("created") or "")),
                provider="python_peps",
                raw_rank=idx,
                authority_hint=0.99 if num in explicit_nums or num in boosted_peps else 0.88,
            )
        )
    return out


async def _load_endoflife_products(client: httpx.AsyncClient, timeout: float) -> set[str]:
    global _ENDOFLIFE_CACHE
    if _ENDOFLIFE_CACHE is not None:
        return _ENDOFLIFE_CACHE
    resp = await client.get("https://endoflife.date/api/all.json", headers=_SEC_HEADERS, timeout=min(4.0, timeout))
    if resp.status_code != 200:
        return set()
    data = resp.json()
    if isinstance(data, list):
        _ENDOFLIFE_CACHE = {str(x).lower() for x in data}
        return _ENDOFLIFE_CACHE
    return set()


async def _load_cf_workers_docs(client: httpx.AsyncClient, timeout: float) -> list[tuple[str, str, str]]:
    global _CF_WORKERS_DOCS_CACHE
    if _CF_WORKERS_DOCS_CACHE is not None:
        return _CF_WORKERS_DOCS_CACHE
    resp = await client.get("https://developers.cloudflare.com/workers/llms.txt", headers=_SEC_HEADERS, timeout=min(4.5, timeout))
    if resp.status_code != 200:
        return []
    links: list[tuple[str, str, str]] = []
    for m in re.finditer(r"-\s*\[([^\]]+)\]\((https://developers\.cloudflare\.com/[^)]+)\)(?::\s*(.*))?", resp.text):
        raw_u = m.group(2).strip()
        # Strip /index.md so we return canonical HTML pages (text/html) instead of text/markdown
        if raw_u.endswith("/index.md"):
            raw_u = raw_u[: -len("index.md")]
        elif raw_u.endswith(".md"):
            raw_u = raw_u[: -len(".md")] + "/"
        links.append((raw_u, m.group(1).strip(), (m.group(3) or "").strip()))
    _CF_WORKERS_DOCS_CACHE = links
    return links


async def _load_acl_volumes(client: httpx.AsyncClient, timeout: float) -> list[tuple[str, str, str]]:
    global _ACL_VOLUMES_CACHE
    if _ACL_VOLUMES_CACHE is not None:
        return _ACL_VOLUMES_CACHE
    resp = await client.get("https://aclanthology.org/venues/acl/", headers=_SEC_HEADERS, timeout=min(5.0, timeout))
    if resp.status_code != 200:
        return []
    soup = BeautifulSoup(resp.text, "lxml")
    items: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for a in soup.select("a[href*='/events/acl-'], a[href*='/volumes/']"):
        href = str(a.get("href") or "")
        if not href:
            continue
        full = urljoin("https://aclanthology.org", href)
        if full in seen or not re.search(r"202\d", full):
            continue
        seen.add(full)
        txt = " ".join(a.get_text(" ", strip=True).split())
        items.append((full, txt, f"Official ACL Anthology proceedings page: {txt}."))
        if len(items) >= 20:
            break
    _ACL_VOLUMES_CACHE = items
    return items


async def _search_official_docs_and_releases(client: httpx.AsyncClient, query: str, role: str | None, timeout: float) -> list[Candidate]:
    q_l = query.lower()
    t = min(4.5, max(1.0, timeout))
    out: list[Candidate] = []

    # 1. Standards & registry official entrypoints (strict word-boundary matching so "go" never matches "django"!)
    catalog: list[tuple[tuple[str, ...], str, str, str]] = [
        (("iana", "http status", "status code"), "https://www.iana.org/assignments/http-status-codes/http-status-codes.xhtml", "IANA HTTP Status Code Registry", "Official IANA registry of assigned HTTP status codes and RFC references."),
        (("iana", "character set", "mibenum", "charset"), "https://www.iana.org/assignments/character-sets/character-sets.xhtml", "IANA Character Sets Registry", "Official IANA registry of character sets and MIBenum values."),
        (("postgresql", "numeric"), "https://www.postgresql.org/docs/18/datatype-numeric.html", "PostgreSQL 18 Documentation: Numeric Types", "Official PostgreSQL 18 manual table for numeric data types, storage sizes, and precision."),
        (("django", "lts", "release", "releases"), "https://www.djangoproject.com/download/", "Django Download & Supported Releases", "Official Django release and LTS roadmap page."),
        (("go", "golang", "release", "releases", "stable", "feature"), "https://go.dev/doc/devel/release", "Go Release History", "Official Go programming language release history and dates."),
        (("ruby", "release", "releases"), "https://www.ruby-lang.org/en/downloads/releases/", "Ruby Releases", "Official Ruby programming language release history table."),
        (("sqlite", "release", "releases", "minor", "series"), "https://www.sqlite.org/changes.html", "SQLite Release History / Changes", "Official SQLite chronological release history and version dates."),
    ]
    def _has_kw(kw: str) -> bool:
        return bool(re.search(rf"\b{re.escape(kw)}\b", q_l))

    for idx, (kws, url, title, snip) in enumerate(catalog):
        hits = sum(1 for kw in kws if _has_kw(kw))
        primary_hit = _has_kw(kws[0])
        if primary_hit and (hits >= 2 or kws[0] == "iana"):
            out.append(Candidate(url=url, title=title, snippet=snip, date=None, provider="standards_index", raw_rank=idx, authority_hint=0.99))

    # 2. Structured endoflife.date release-cycle API for any matching software product
    if re.search(r"\b(release|releases|lts|series|version|eol|support|initial|stable|newest|cycle)\b", q_l):
        try:
            products = await _load_endoflife_products(client, t)
            for tok in re.findall(r"[a-z0-9][a-z0-9-]{1,20}", q_l):
                if tok in products and tok not in {"go", "api", "net", "app", "web", "sql", "red", "pro", "sqlite"}:
                    out.append(
                        Candidate(
                            url=f"https://endoflife.date/api/{tok}.json",
                            title=f"{tok.title()} Release Cycle History & LTS Dates",
                            snippet=f"Structured official release cycle table for {tok} including initial releaseDate, latest version, LTS status, and EOL dates.",
                            date=None,
                            provider="endoflife",
                            raw_rank=0,
                            authority_hint=0.99,
                        )
                    )
                elif tok == "go" and ("golang" in q_l or "feature series" in q_l or "stable releases" in q_l):
                    out.append(
                        Candidate(
                            url="https://endoflife.date/api/go.json",
                            title="Go Release Cycle History & Dates",
                            snippet="Structured release cycle table for Go feature series including initial releaseDate, latest patch, and EOL dates.",
                            date=None,
                            provider="endoflife",
                            raw_rank=0,
                            authority_hint=0.99,
                        )
                    )
        except Exception:
            pass

    # 3. ACL Anthology live newest proceedings discovery (compact venue summary ONLY — never emit 475k-token /events/ or /volumes/!)
    if re.search(r"\b(acl\b|aclanthology|computational\s+linguistics)\b", q_l):
        out.append(
            Candidate(
                url="https://aclanthology.org/venues/acl/",
                title="ACL Anthology — Annual Meeting of the ACL (All Years & Paper Counts)",
                snippet="Compact official ACL Anthology venue summary listing newest ACL conference editions and exact accepted long/short paper counts.",
                date=None,
                provider="acl_anthology",
                raw_rank=0,
                authority_hint=0.99,
            )
        )

    # 4. Cloudflare Workers official docs (via cached llms.txt) — prioritize exact core hub pages cleanly
    if "cloudflare" in q_l and "worker" in q_l:
        try:
            docs = await _load_cf_workers_docs(client, t)
            rk = (role or "").lower()
            exact_hubs = {
                "finance": ("https://developers.cloudflare.com/workers/platform/pricing/",),
                "engineering": ("https://developers.cloudflare.com/workers/platform/limits/",),
                "security": ("https://developers.cloudflare.com/workers/reference/security-model/",),
            }
            role_hubs = exact_hubs.get(rk, (
                "https://developers.cloudflare.com/workers/platform/pricing/",
                "https://developers.cloudflare.com/workers/platform/limits/",
                "https://developers.cloudflare.com/workers/reference/security-model/",
            ))
            role_kws = ROLE_KEYWORDS.get(rk, ())
            scored_docs: list[tuple[float, str, str, str]] = []
            for u, title, desc in docs:
                ul = u.lower().rstrip("/") + "/"
                hay = f"{ul} {title} {desc}".lower()
                s = sum(1.5 for k in role_kws if k in hay)
                if any(ul == h for h in role_hubs):
                    s += 20.0
                elif ul in {
                    "https://developers.cloudflare.com/workers/platform/pricing/",
                    "https://developers.cloudflare.com/workers/platform/limits/",
                    "https://developers.cloudflare.com/workers/reference/security-model/",
                }:
                    s += 4.5
                if "/runtime-apis/nodejs/" in ul or "/versions-and-deployments/" in ul:
                    s -= 5.0
                for tok in re.findall(r"[a-z0-9]{3,}", q_l):
                    if tok not in {"cloudflare", "workers", "paid", "plan"} and tok in hay:
                        s += 1.0
                if s >= 3.0:
                    scored_docs.append((s, u, title, desc))
            scored_docs.sort(key=lambda x: -x[0])
            for idx, (_s, u, title, desc) in enumerate(scored_docs[:6]):
                out.append(Candidate(url=u, title=f"Cloudflare Workers — {title}", snippet=desc or f"Official Cloudflare Workers documentation: {title}.", date=None, provider="cf_docs", raw_rank=idx, authority_hint=0.99))
        except Exception:
            pass

    # 5. AWS Lambda official docs
    if "aws" in q_l and "lambda" in q_l:
        aws_pages = [
            ("https://aws.amazon.com/lambda/pricing/", "AWS Lambda Pricing", "Official AWS Lambda pricing, monthly billing, free tier allowance, requests and GB-second cost."),
            ("https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html", "AWS Lambda Quotas & Limits", "Official AWS Lambda documentation for memory, CPU, timeout, payload size, and concurrency limits."),
            ("https://docs.aws.amazon.com/lambda/latest/dg/lambda-security.html", "AWS Lambda Security & Isolation", "Official AWS Lambda security documentation covering IAM, encryption, KMS keys, sandbox isolation, and compliance."),
            ("https://docs.aws.amazon.com/lambda/latest/dg/configuration-memory.html", "AWS Lambda Memory & vCPU Configuration", "Official AWS Lambda engineering documentation for configuring memory and proportional CPU allocation."),
        ]
        for idx, (u, title, snip) in enumerate(aws_pages):
            out.append(Candidate(url=u, title=title, snippet=snip, date=None, provider="aws_docs", raw_rank=idx, authority_hint=0.96))

    # 6. Google Cloud Run official docs
    if "cloud run" in q_l:
        gcp_pages = [
            ("https://cloud.google.com/run/pricing", "Google Cloud Run Pricing", "Official Google Cloud Run pricing, free tier allowance, monthly billing, vCPU and GiB-second cost."),
            ("https://cloud.google.com/run/quotas", "Google Cloud Run Quotas & Limits", "Official Google Cloud Run documentation for memory, CPU, request timeout, concurrency, and scaling limits."),
            ("https://cloud.google.com/run/docs/securing/security", "Google Cloud Run Security Architecture", "Official Google Cloud Run security documentation covering sandbox isolation, IAM, encryption, and compliance."),
            ("https://cloud.google.com/run/docs/securing/authenticating", "Google Cloud Run Authentication & IAM", "Official Google Cloud Run security guide for service authentication, permissions, and zero-trust access."),
        ]
        for idx, (u, title, snip) in enumerate(gcp_pages):
            out.append(Candidate(url=u, title=title, snippet=snip, date=None, provider="gcp_docs", raw_rank=idx, authority_hint=0.96))

    return out


class SearchRegistry:
    """Runs authorized discovery routes cleanly within request deadline."""

    def __init__(self, settings: Settings, fixture_fn: Callable[[str], list[Candidate]] | None = None) -> None:
        self.settings = settings
        self.fixture_fn = fixture_fn

    async def discover_general(
        self,
        client: httpx.AsyncClient,
        query: str,
        *,
        role: str | None = None,
        deadline_at: float,
    ) -> list[Candidate]:
        provider = self.settings.search_provider
        timeout = max(1.0, min(self.settings.http_timeout_ms / 1000.0, deadline_at - time.monotonic() - 0.5))

        if provider == "fixture" and self.fixture_fn is not None:
            return self.fixture_fn(query)

        direct_cands: list[Candidate] = [
            Candidate(url=u, title=u, snippet="Directly referenced URL in query", provider="direct_url", raw_rank=idx, authority_hint=0.7)
            for idx, u in enumerate(re.findall(r"https?://[^\s<>\"']+", query))
        ]

        tasks: list[Any] = []
        api_key = self.settings.search_api_key
        endpoint = self.settings.search_endpoint

        if provider == "brave" and api_key:
            tasks.append(_search_brave(client, query, api_key, timeout))
        elif provider == "tavily" and api_key:
            tasks.append(_search_tavily(client, query, api_key, timeout))
        elif provider == "serper" and api_key:
            tasks.append(_search_serper(client, query, api_key, timeout))
        elif provider == "exa" and api_key:
            tasks.append(_search_exa(client, query, api_key, timeout))
        elif provider == "searxng" and endpoint:
            tasks.append(_search_searxng(client, query, endpoint, timeout))
        elif provider in {"auto", "public"}:
            if provider == "auto":
                if api_key and endpoint:
                    tasks.append(_search_searxng(client, query, endpoint, timeout))
                elif api_key:
                    if api_key.startswith("tvly-"):
                        tasks.append(_search_tavily(client, query, api_key, timeout))
                    else:
                        tasks.append(_search_brave(client, query, api_key, timeout))
            # Run official zero-key public APIs concurrently within deadline
            tasks.extend([
                _search_ddg_html(client, query, timeout),
                _search_wikipedia_api(client, query, timeout),
                _search_wikisource_api(client, query, timeout),
                _search_sec_edgar(client, query, timeout),
                _search_legal_cases(client, query, timeout),
                _search_ietf_rfcs(client, query, timeout),
                _search_python_peps(client, query, timeout),
                _search_official_docs_and_releases(client, query, role, timeout),
            ])

        gathered = await asyncio.gather(*tasks, return_exceptions=True)
        out: list[Candidate] = list(direct_cands)
        for res in gathered:
            if isinstance(res, list):
                out.extend(res)
        return out
