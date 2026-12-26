"""URL validation, canonicalization, and SSRF defense."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.config import Settings

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
}


class UnsafeURLError(ValueError):
    """Raised when a URL fails scheme, credential, or SSRF policy."""


def extract_origin(url: str) -> str:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port
    default_port = 80 if scheme == "http" else 443 if scheme == "https" else None
    if port and port != default_port:
        return f"{scheme}://{host}:{port}"
    return f"{scheme}://{host}"


def canonicalize_url(url: str) -> str:
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not host:
        return url.strip()
    port = parsed.port
    default_port = 80 if scheme == "http" else 443 if scheme == "https" else None
    netloc = f"{host}:{port}" if port and port != default_port else host
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]:{port}" if port and port != default_port else f"[{host}]"

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    # Strip known tracking params; keep meaningful query params (version/page/id/q) sorted
    params = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    params.sort()
    query = urlencode(params, doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def is_allowlisted_host(hostname: str, settings: Settings) -> bool:
    host = hostname.strip().lower().rstrip(".")
    for entry in settings.allowed_bench_hosts:
        rule = entry.strip().lower().rstrip(".")
        if not rule:
            continue
        if rule.startswith("."):
            if host.endswith(rule) and len(host) > len(rule):
                return True
        elif host == rule:
            return True
    for entry in settings.allow_local_fixture_hosts:
        rule = entry.strip().lower().rstrip(".")
        if rule and host == rule:
            return True
    return False


def is_bench_host(hostname: str, settings: Settings) -> bool:
    host = hostname.strip().lower().rstrip(".")
    for entry in settings.allowed_bench_hosts:
        rule = entry.strip().lower().rstrip(".")
        if not rule:
            continue
        if rule.startswith("."):
            if host.endswith(rule) and len(host) > len(rule):
                return True
        elif host == rule:
            return True
    return False


def is_account_allowed_for_url(url: str, login_url: str, settings: Settings) -> bool:
    """Allow account credentials only on narrowly authorized benchmark/fixture hosts and same-site origin."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if not is_allowlisted_host(host, settings):
        return False
    if login_url:
        lp = urlparse(login_url)
        lhost = (lp.hostname or "").lower()
        if not lhost or not is_allowlisted_host(lhost, settings):
            return False
        if extract_origin(url) != extract_origin(login_url):
            # Allow same registrable bench subdomain only if exact host matches suffix
            return host == lhost
    return True


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_url(url: str, settings: Settings, *, resolve_dns: bool = True) -> str:
    """Validate URL scheme, credentials, and SSRF IP safety."""
    if not isinstance(url, str) or not url.strip():
        raise UnsafeURLError("URL must be a non-empty string")
    raw = url.strip()
    if any(ch.isspace() for ch in raw):
        raise UnsafeURLError("URL must not contain whitespace")
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeURLError(f"Unsupported URL scheme: {parsed.scheme or 'none'}")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeURLError("Embedded URL credentials are forbidden")
    host = parsed.hostname
    if not host:
        raise UnsafeURLError("URL is missing a hostname")
    host_l = host.lower().rstrip(".")

    # Explicit narrow allowlist bypasses private/loopback IP check for authorized fixture/bench hosts
    allowlisted = is_allowlisted_host(host_l, settings)
    if allowlisted:
        return raw

    # Reject obvious internal hostnames immediately
    if host_l in {"localhost", "metadata.google.internal"} or host_l.endswith(".internal") or host_l.endswith(".localhost"):
        raise UnsafeURLError(f"Blocked internal host: {host_l}")

    # Direct IP literal check
    try:
        ip_lit = ipaddress.ip_address(host_l)
    except ValueError:
        ip_lit = None
    if ip_lit is not None:
        if _is_forbidden_ip(ip_lit):
            raise UnsafeURLError(f"Blocked non-public IP address: {host_l}")
        return raw

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
        try:
            infos = socket.getaddrinfo(host_l, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise UnsafeURLError(f"DNS resolution failed for {host_l}: {exc}") from exc
        if not infos:
            raise UnsafeURLError(f"DNS resolution returned no addresses for {host_l}")
        for info in infos:
            addr = info[4][0]
            try:
                ip_obj = ipaddress.ip_address(addr)
            except ValueError:
                continue
            if _is_forbidden_ip(ip_obj):
                raise UnsafeURLError(f"Blocked host {host_l} resolving to non-public IP")
    return raw
