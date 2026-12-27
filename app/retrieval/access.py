"""Access classification (login shell, JS shell, soft 404, challenge) & scoped account sessions."""

from __future__ import annotations

import re
import threading
import warnings
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from app.config import Settings
from app.contract import AccountInput
from app.retrieval.url_policy import extract_origin, is_account_allowed_for_url, validate_url

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

AccessClass = str  # ok | auth_required | forbidden | challenge | soft_404 | js_shell | empty | unsupported_media

_CHALLENGE_RE = re.compile(
    r"(verify you are human|checking your browser|cf-challenge|attention required! \| cloudflare|"
    r"just a moment\.\.\.|recaptcha|hcaptcha|turnstile|bot detection|access denied.*ray id)",
    re.I,
)
_LOGIN_TITLE_RE = re.compile(r"\b(sign in|log in|login|authenticate|members only|account required)\b", re.I)
_LOGIN_BODY_RE = re.compile(
    r"(please\s+(?:sign|log)\s+in\s+to\s+(?:view|continue|read|see|access|reply)|"
    r"(?:sign|log)\s+in\s+to\s+(?:continue|view|read|see|access|reply)|"
    r"0\s+replies\s+shown|"
    r"(?:sign\s+in|login|log\s+in|authentication)\s+required|"
    r"must\s+be\s+(?:logged|signed)\s+in|"
    r"members[- ]only(?:\s+content)?|"
    r"enter\s+your\s+(?:username|email)\s+and\s+password|"
    r"session\s+expired)",
    re.I,
)
_SOFT_404_TITLE_RE = re.compile(r"\b(404|page not found|not found|does not exist|moved permanently)\b", re.I)
_SOFT_404_BODY_RE = re.compile(
    r"(page (you requested )?(could not be found|was not found|does not exist)|nothing here|error 404)",
    re.I,
)
_JS_ROOT_IDS = {"root", "app", "__next", "__nuxt", "gatsby-focus-wrapper"}


@dataclass(frozen=True)
class AccessClassification:
    kind: AccessClass
    reason: str


def _visible_text_len(soup: BeautifulSoup) -> tuple[int, str]:
    clone = BeautifulSoup(str(soup), "lxml")
    for tag in clone(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = " ".join(clone.get_text(" ").split())
    return len(text), text


def classify_html_response(status_code: int, final_url: str, html: str, content_type: str = "text/html") -> AccessClassification:
    """Classify HTTP response carefully without false-positiving on normal pages with 'Sign in' nav links."""
    if status_code == 401:
        return AccessClassification("auth_required", "HTTP 401 Unauthorized")
    if status_code == 403:
        if _CHALLENGE_RE.search(html[:8000]):
            return AccessClassification("challenge", "HTTP 403 anti-bot challenge detected")
        return AccessClassification("forbidden", "HTTP 403 Forbidden")
    if status_code == 404 or status_code == 410:
        return AccessClassification("soft_404", f"HTTP {status_code}")

    if not html or not html.strip():
        return AccessClassification("empty", "Empty response body")

    ct = (content_type or "").lower()
    if (
        "html" not in ct
        and "xhtml" not in ct
        and "xml" not in ct
        and "text/plain" not in ct
        and "text/markdown" not in ct
        and "text/csv" not in ct
        and "application/csv" not in ct
    ):
        return AccessClassification("unsupported_media", f"Unsupported media type: {ct}")

    if _CHALLENGE_RE.search(html[:12000]) and len(html) < 40_000:
        # Avoid flagging long articles that merely discuss Cloudflare/CAPTCHA
        soup_chk = BeautifulSoup(html, "lxml")
        vlen, _ = _visible_text_len(soup_chk)
        if vlen < 500:
            return AccessClassification("challenge", "Anti-bot challenge page detected")

    soup = BeautifulSoup(html, "lxml")
    title = " ".join((soup.title.string if soup.title and soup.title.string else "").split())
    vlen, body_text = _visible_text_len(soup)

    # Check if URL redirected onto a login page path
    path_l = urlparse(final_url).path.lower()
    on_login_path = any(seg in path_l for seg in ("/login", "/signin", "/sign-in", "/auth/login", "/sso"))

    # Inspect password forms vs substantive content
    pw_inputs = soup.find_all("input", attrs={"type": re.compile(r"^password$", re.I)})
    article_el = soup.find(["article", "main"])
    main_text_len = len(" ".join(article_el.get_text(" ").split())) if article_el else 0
    has_substantive_table = any(len(t.find_all("tr")) >= 3 for t in soup.find_all("table"))

    if pw_inputs:
        # True login shell: has password input AND little substantive content outside the form
        if on_login_path or _LOGIN_TITLE_RE.search(title) or vlen < 1200 or (main_text_len < 600 and not has_substantive_table):
            return AccessClassification("auth_required", "HTTP 200 login form shell detected")

    # Login message wall without password input (e.g. "Please sign in to view this thread")
    if vlen < 900 and not has_substantive_table and (_LOGIN_TITLE_RE.search(title) or _LOGIN_BODY_RE.search(body_text)):
        return AccessClassification("auth_required", "HTTP 200 authentication required wall")

    # Soft 404 check
    if vlen < 700 and not has_substantive_table and (_SOFT_404_TITLE_RE.search(title) or _SOFT_404_BODY_RE.search(body_text)):
        return AccessClassification("soft_404", "Soft 404 page detected")

    # Dynamic JS shell check: minimal visible text + script tags / SPA mount div
    scripts = soup.find_all("script")
    has_mount = any((el.get("id") or "").lower() in _JS_ROOT_IDS for el in soup.find_all(["div", "main"]))
    has_noscript_js_msg = any(
        re.search(r"(enable javascript|javascript is required|requires javascript)", ns.get_text(" "), re.I)
        for ns in soup.find_all("noscript")
    )
    if vlen < 220 and not has_substantive_table and (has_mount or has_noscript_js_msg or len(scripts) >= 1):
        # Confirm it's not a tiny static page with no dynamic loader
        if has_mount or has_noscript_js_msg or any(s.get("src") or len(s.get_text()) > 60 for s in scripts):
            return AccessClassification("js_shell", f"Client-side JS shell ({vlen} visible chars, {len(scripts)} scripts)")

    return AccessClassification("ok", "ok")


def parse_cookie_header(cookie_str: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in (cookie_str or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k:
            cookies[k] = v
    return cookies


class AccountSessionManager:
    """Isolated per-(origin, account_scope_hash) cookie store for authorized benchmark sites."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cookies: dict[tuple[str, str], dict[str, str]] = {}

    def get_cookies(self, origin: str, account: AccountInput | None, settings: Settings, target_url: str) -> dict[str, str]:
        if account is None or not account.has_credentials():
            return {}
        if not is_account_allowed_for_url(target_url, account.login_url, settings):
            return {}
        scope = account.scope_hash(origin)
        merged: dict[str, str] = {}
        with self._lock:
            merged.update(self._cookies.get((origin, scope), {}))
        if account.cookie:
            merged.update(parse_cookie_header(account.cookie))
        return merged

    def store_cookies(self, origin: str, account: AccountInput, cookies: httpx.Cookies) -> None:
        scope = account.scope_hash(origin)
        if not scope:
            return
        with self._lock:
            jar = self._cookies.setdefault((origin, scope), {})
            for name, val in cookies.items():
                jar[name] = val

    async def try_form_login(
        self,
        client: httpx.AsyncClient,
        target_url: str,
        account: AccountInput,
        settings: Settings,
    ) -> bool:
        """Attempt legitimate HTML login form submission strictly on authorized same-origin login_url."""
        if not (account.login_url and account.username and account.password):
            return False
        if not is_account_allowed_for_url(target_url, account.login_url, settings):
            return False

        origin = extract_origin(target_url)
        login_url = validate_url(account.login_url, settings)
        if extract_origin(login_url) != origin:
            return False

        try:
            resp = await client.get(login_url, follow_redirects=False, timeout=settings.http_timeout_ms / 1000.0)
            if resp.status_code >= 400:
                return False
            soup = BeautifulSoup(resp.text, "lxml")
            form = None
            for f in soup.find_all("form"):
                if f.find("input", attrs={"type": re.compile(r"^password$", re.I)}):
                    form = f
                    break
            if form is None:
                return False

            action = form.get("action") or login_url
            post_url = validate_url(urljoin(str(resp.url), action), settings)
            if extract_origin(post_url) != origin:
                return False

            data: dict[str, str] = {}
            user_field = None
            pw_field = None
            for inp in form.find_all("input"):
                name = inp.get("name")
                if not name:
                    continue
                itype = (inp.get("type") or "text").lower()
                if itype == "password":
                    pw_field = name
                    data[name] = account.password
                elif itype in {"text", "email"} and user_field is None:
                    if re.search(r"(user|email|login|name|id)", name, re.I):
                        user_field = name
                    else:
                        user_field = name
                    data[name] = account.username
                elif itype == "hidden":
                    data[name] = inp.get("value") or ""
                elif itype in {"submit", "checkbox"} and inp.get("value"):
                    if itype == "submit":
                        data[name] = inp.get("value") or ""

            if not pw_field:
                return False
            if user_field is None:
                data["username"] = account.username

            jar = httpx.Cookies()
            for k, v in resp.cookies.items():
                jar.set(k, v)

            post_resp = await client.post(
                post_url,
                data=data,
                cookies=jar,
                follow_redirects=False,
                timeout=settings.http_timeout_ms / 1000.0,
            )
            combined = httpx.Cookies()
            for k, v in resp.cookies.items():
                combined.set(k, v)
            for k, v in post_resp.cookies.items():
                combined.set(k, v)

            # Consider success if redirect or 200 without returning login form
            if post_resp.status_code in {301, 302, 303, 307, 308}:
                if combined:
                    self.store_cookies(origin, account, combined)
                return bool(combined)
            if post_resp.status_code == 200 and post_resp.cookies:
                self.store_cookies(origin, account, combined)
                return True
            return False
        except Exception:
            return False
