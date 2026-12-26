"""Adaptive HTTP-first fetcher with streaming caps, SSRF-safe redirects, retries & conditional GET."""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from app.config import Settings
from app.contract import AccountInput
from app.retrieval.access import AccountSessionManager
from app.retrieval.url_policy import UnsafeURLError, extract_origin, validate_url


class FetchError(RuntimeError):
    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code  # blocked | unsupported | not_found | timeout | too_large | error
        self.status_code = status_code


@dataclass
class FetchResult:
    requested_url: str
    final_url: str
    status_code: int
    content_type: str
    content: bytes
    text: str | None
    etag: str | None
    last_modified: str | None
    content_hash: str
    truncated: bool
    not_modified: bool = False
    is_pdf: bool = False


def _detect_charset(content_type: str, raw: bytes) -> str:
    ct_l = (content_type or "").lower()
    if "charset=" in ct_l:
        cs = ct_l.split("charset=", 1)[1].split(";", 1)[0].strip().strip('"').strip("'")
        if cs:
            return cs
    # Sniff meta charset quickly
    head = raw[:2048].decode("latin-1", errors="ignore")
    import re

    m = re.search(r'<meta[^>]+charset=["\']?\s*([A-Za-z0-9._-]+)', head, re.I)
    if m:
        return m.group(1)
    try:
        raw[:4096].decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "latin-1"


def _is_pdf_bytes(content_type: str, url: str, data: bytes) -> bool:
    if data[:5] == b"%PDF-":
        return True
    if "application/pdf" in (content_type or "").lower():
        return True
    return url.lower().split("?", 1)[0].endswith(".pdf") and data[:4] == b"%PDF"


def _retry_after_seconds(header: str | None) -> float | None:
    if not header:
        return None
    header = header.strip()
    if header.isdigit():
        return min(5.0, float(header))
    return None


class AdaptiveFetcher:
    def __init__(self, settings: Settings, sessions: AccountSessionManager) -> None:
        self.settings = settings
        self.sessions = sessions
        self._client = httpx.AsyncClient(
            verify=True,
            follow_redirects=False,
            http2=False,
            headers={"User-Agent": settings.user_agent, "Accept": "text/html,application/xhtml+xml,application/pdf,application/json,text/plain;q=0.9,*/*;q=0.1"},
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
        self._host_sems: dict[str, asyncio.Semaphore] = {}

    @property
    def client(self) -> httpx.AsyncClient:
        return self._client

    def _host_sem(self, url: str) -> asyncio.Semaphore:
        origin = extract_origin(url)
        if origin not in self._host_sems:
            self._host_sems[origin] = asyncio.Semaphore(4)
        return self._host_sems[origin]

    async def fetch(
        self,
        url: str,
        *,
        account: AccountInput | None = None,
        deadline_at: float | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        max_bytes: int | None = None,
    ) -> FetchResult:
        cap = max_bytes or self.settings.max_fetch_bytes
        deadline = deadline_at or (time.monotonic() + self.settings.request_deadline_ms / 1000.0)
        current_url = validate_url(url, self.settings)
        initial_origin = extract_origin(current_url)

        async with self._host_sem(current_url):
            redirects = 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0.2:
                    raise FetchError("timeout", f"Deadline exceeded before fetching {current_url}")

                timeout_s = min(self.settings.http_timeout_ms / 1000.0, max(0.5, remaining))
                req_headers: dict[str, str] = {}
                if etag and redirects == 0:
                    req_headers["If-None-Match"] = etag
                if last_modified and redirects == 0:
                    req_headers["If-Modified-Since"] = last_modified

                # Only attach cookies when staying on the authorized initial origin
                cookies: dict[str, str] = {}
                if account is not None and extract_origin(current_url) == initial_origin:
                    cookies = self.sessions.get_cookies(initial_origin, account, self.settings, current_url)

                attempt = 0
                while True:
                    try:
                        async with self._client.stream(
                            "GET",
                            current_url,
                            headers=req_headers,
                            cookies=cookies or None,
                            timeout=timeout_s,
                        ) as resp:
                            status = resp.status_code
                            if status == 304:
                                return FetchResult(
                                    requested_url=url,
                                    final_url=str(resp.url),
                                    status_code=304,
                                    content_type=resp.headers.get("content-type", ""),
                                    content=b"",
                                    text=None,
                                    etag=resp.headers.get("etag") or etag,
                                    last_modified=resp.headers.get("last-modified") or last_modified,
                                    content_hash="",
                                    truncated=False,
                                    not_modified=True,
                                )

                            if status in {301, 302, 303, 307, 308}:
                                loc = resp.headers.get("location")
                                if not loc:
                                    raise FetchError("error", f"Redirect HTTP {status} missing Location")
                                if redirects >= self.settings.max_redirects:
                                    raise FetchError("blocked", f"Too many redirects (> {self.settings.max_redirects})")
                                next_url = urljoin(current_url, loc)
                                try:
                                    current_url = validate_url(next_url, self.settings)
                                except UnsafeURLError as exc:
                                    raise FetchError("blocked", str(exc)) from exc
                                redirects += 1
                                break  # break retry loop, follow next redirect hop

                            if status in {429, 502, 503, 504} and attempt < 2:
                                wait_s = _retry_after_seconds(resp.headers.get("retry-after")) or (0.4 * (2**attempt))
                                if time.monotonic() + wait_s + 0.5 < deadline:
                                    await asyncio.sleep(wait_s)
                                    attempt += 1
                                    continue

                            ct = resp.headers.get("content-type", "")
                            chunks: list[bytes] = []
                            total = 0
                            truncated = False
                            async for chunk in resp.aiter_bytes(chunk_size=16384):
                                total += len(chunk)
                                if total > cap:
                                    keep = max(0, cap - (total - len(chunk)))
                                    if keep:
                                        chunks.append(chunk[:keep])
                                    truncated = True
                                    break
                                chunks.append(chunk)
                                if time.monotonic() >= deadline:
                                    truncated = True
                                    break

                            raw = b"".join(chunks)
                            is_pdf = _is_pdf_bytes(ct, str(resp.url), raw)
                            text: str | None = None
                            if not is_pdf:
                                cs = _detect_charset(ct, raw)
                                try:
                                    text = raw.decode(cs, errors="replace")
                                except LookupError:
                                    text = raw.decode("utf-8", errors="replace")

                            content_hash = hashlib.sha256(raw).hexdigest()
                            return FetchResult(
                                requested_url=url,
                                final_url=str(resp.url),
                                status_code=status,
                                content_type=ct,
                                content=raw,
                                text=text,
                                etag=resp.headers.get("etag"),
                                last_modified=resp.headers.get("last-modified"),
                                content_hash=content_hash,
                                truncated=truncated,
                                is_pdf=is_pdf,
                            )
                    except (TimeoutError, httpx.TimeoutException) as exc:
                        if attempt < 1 and (deadline - time.monotonic()) > 2.0:
                            attempt += 1
                            continue
                        raise FetchError("timeout", f"Request timed out fetching {current_url}") from exc
                    except httpx.RequestError as exc:
                        raise FetchError("blocked", f"Network/TLS error fetching {current_url}: {type(exc).__name__}") from exc
                else:
                    continue
                # Redirect hop loop continues
                continue

    async def close(self) -> None:
        await self._client.aclose()
