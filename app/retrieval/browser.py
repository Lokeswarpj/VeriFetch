"""Lazy singleton headless Chromium renderer (Playwright) for JS-shell fallback."""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

from app.config import Settings
from app.retrieval.url_policy import is_allowlisted_host, validate_url


class BrowserRenderer:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._sem = asyncio.Semaphore(settings.browser_max_concurrency)
        self._pw = None
        self._browser = None
        self._init_lock = asyncio.Lock()

    async def _ensure_browser(self):
        async with self._init_lock:
            if self._browser is not None:
                return self._browser
            from playwright.async_api import async_playwright

            self._pw = await async_playwright().start()
            self._browser = await self._pw.chromium.launch(headless=True)
            return self._browser

    async def render(
        self,
        url: str,
        *,
        timeout_ms: int | None = None,
        cookies: dict[str, str] | None = None,
    ) -> tuple[str, str, int]:
        """Render URL in an isolated browser context, returning (final_url, html, status_code)."""
        safe_url = validate_url(url, self.settings)
        timeout = timeout_ms or self.settings.browser_timeout_ms
        async with self._sem:
            browser = await self._ensure_browser()
            context = await browser.new_context(
                user_agent=self.settings.user_agent,
                ignore_https_errors=False,
                java_script_enabled=True,
            )
            try:
                if cookies:
                    parsed = urlparse(safe_url)
                    host = parsed.hostname or ""
                    if is_allowlisted_host(host, self.settings):
                        await context.add_cookies(
                            [
                                {
                                    "name": k,
                                    "value": v,
                                    "domain": host,
                                    "path": "/",
                                }
                                for k, v in cookies.items()
                            ]
                        )

                page = await context.new_page()

                async def _route_handler(route):
                    req = route.request
                    if req.resource_type in {"image", "media", "font", "stylesheet"}:
                        await route.abort()
                        return
                    try:
                        validate_url(req.url, self.settings, resolve_dns=False)
                    except ValueError:
                        await route.abort()
                        return
                    await route.continue_()

                await page.route("**/*", _route_handler)
                resp = await page.goto(safe_url, wait_until="domcontentloaded", timeout=timeout)
                try:
                    await page.wait_for_load_state("networkidle", timeout=min(4000, timeout))
                except Exception:
                    pass
                # Tiny settle for client-side hydration
                await page.wait_for_timeout(150)
                html = await page.content()
                final_url = page.url
                status = resp.status if resp is not None else 200
                return final_url, html, status
            finally:
                await context.close()

    async def close(self) -> None:
        async with self._init_lock:
            if self._browser is not None:
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None
