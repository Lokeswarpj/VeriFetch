"""End-to-end integration tests running the real foreground server.py against the local fixture server."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

from tests.fixtures.server import FixtureServer

ROOT = Path(__file__).resolve().parent.parent.parent
CONTRACT = "agent-search/1"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_ready(base_url: str, timeout_s: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.15)
    raise RuntimeError(f"Server did not become ready at {base_url} within {timeout_s}s")


def _start_engine(port: int, db_path: Path, fixture_host: str = "127.0.0.1") -> subprocess.Popen:
    env = dict(os.environ)
    env.update(
        {
            "PORT": str(port),
            "HOST": "127.0.0.1",
            "DB_PATH": str(db_path),
            "ALLOW_LOCAL_FIXTURE_HOSTS": fixture_host,
            "ALLOWED_BENCH_HOSTS": ".sites.hack.produck.dev",
            "BROWSER_ENABLED": "true",
            "CACHE_TTL_SECONDS": "1",
        }
    )
    return subprocess.Popen(
        [sys.executable, str(ROOT / "server.py"), "--port", str(port)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


@pytest.fixture(scope="module")
def fixture_srv():
    with FixtureServer() as srv:
        yield srv


@pytest.fixture(scope="module")
def engine(fixture_srv: FixtureServer):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_path = Path(tmp) / "test.db"
        port = _free_port()
        base = f"http://127.0.0.1:{port}"
        proc = _start_engine(port, db_path)
        try:
            _wait_ready(base)
            yield {"base": base, "db_path": db_path, "port": port, "fixture": fixture_srv}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


def _post(base: str, path: str, body: dict) -> httpx.Response:
    return httpx.post(f"{base}{path}", json=body, follow_redirects=False, timeout=20.0)


def test_source_search_url_html_json_and_js(engine):
    base = engine["base"]
    fbase = engine["fixture"].base_url

    # HTML search
    r1 = _post(base, "/find", {"contract": CONTRACT, "query": "Cobalt balance sheet", "role": "finance", "freshness": None, "source": {"search_url": f"{fbase}/search-html"}})
    assert r1.status_code == 200
    assert 300 > r1.status_code >= 200
    data1 = r1.json()
    assert data1["results"] and data1["results"][0]["url"].endswith("/financial")
    assert set(data1.keys()) == {"results"}

    # JSON search
    r2 = _post(base, "/find", {"contract": CONTRACT, "query": "Solaris chart", "role": None, "freshness": None, "source": {"search_url": f"{fbase}/search-json"}})
    assert r2.status_code == 200
    assert r2.json()["results"][0]["url"].endswith("/charts")

    # JS-rendered search fallback via Playwright
    r3 = _post(base, "/find", {"contract": CONTRACT, "query": "pump forum", "role": "engineering", "freshness": None, "source": {"search_url": f"{fbase}/search-js"}})
    assert r3.status_code == 200
    assert r3.json()["results"][0]["url"].endswith("/spa")


def test_inspect_and_open_long_financial_pdf_and_charts(engine):
    base = engine["base"]
    fbase = engine["fixture"].base_url

    # Financial table
    ri = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/financial", "query": "deferred tax assets 2023"})
    assert ri.status_code == 200
    oi = ri.json()
    assert set(oi.keys()) == {"outline", "warnings"}
    assert oi["outline"] and oi["outline"][0]["kind"] == "table"
    sid = oi["outline"][0]["slice_id"]
    ro = _post(base, "/open", {"contract": CONTRACT, "url": f"{fbase}/financial", "slice_id": sid})
    assert ro.status_code == 200
    oo = ro.json()
    assert set(oo.keys()) == {"slice_id", "kind", "content", "date", "warnings"}
    assert oo["slice_id"] == sid and "215.3" in oo["content"] and "(47.8)" in oo["content"]

    # PDF multi-column & scanned
    rp = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/pdf-multicol", "query": "sensitivity mV/Pa"})
    assert rp.status_code == 200 and rp.json()["outline"]
    rs = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/pdf-scanned", "query": "anything"})
    assert rs.status_code == 200
    assert any(w["code"] == "partial" for w in rs.json()["warnings"])


def test_login_shell_auth_form_cookie_and_cross_account_isolation(engine):
    base = engine["base"]
    fbase = engine["fixture"].base_url

    # Unauthenticated -> HTTP 200 login shell detected with login_required warning
    r_no = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/gated", "query": "private token"})
    assert r_no.status_code == 200
    assert any(w["code"] == "login_required" for w in r_no.json()["warnings"])

    # Normal page with "Sign in" link -> NOT falsely flagged
    r_norm = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/handbook", "query": "memory pool"})
    assert r_norm.status_code == 200
    assert not any(w["code"] == "login_required" for w in r_norm.json()["warnings"])
    assert r_norm.json()["outline"]

    # Authenticated via cookie (Alice)
    alice = {"username": "alice", "password": "", "login_url": f"{fbase}/login", "cookie": "vf_session=alice_cookie_xyz"}
    r_a = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/gated", "query": "private token", "account": alice})
    assert r_a.status_code == 200 and r_a.json()["outline"]
    sid_a = r_a.json()["outline"][0]["slice_id"]
    open_a = _post(base, "/open", {"contract": CONTRACT, "url": f"{fbase}/gated", "slice_id": sid_a, "account": alice})
    assert open_a.status_code == 200 and "ALPHA-9142" in open_a.json()["content"]

    # Cross-account isolation: Bob and anonymous MUST NOT open Alice's slice!
    bob = {"username": "bob", "password": "", "login_url": f"{fbase}/login", "cookie": "vf_session=bob_cookie_abc"}
    assert _post(base, "/open", {"contract": CONTRACT, "url": f"{fbase}/gated", "slice_id": sid_a, "account": bob}).json()["error"]["code"] == "not_found"
    assert _post(base, "/open", {"contract": CONTRACT, "url": f"{fbase}/gated", "slice_id": sid_a}).json()["error"]["code"] == "not_found"

    # Authenticated via HTML form login with CSRF (Bob)
    bob_form = {"username": "bob", "password": "bob-pw-secret", "login_url": f"{fbase}/login", "cookie": ""}
    r_bf = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/gated", "query": "private token", "account": bob_form})
    assert r_bf.status_code == 200 and r_bf.json()["outline"]
    sid_b = r_bf.json()["outline"][0]["slice_id"]
    open_b = _post(base, "/open", {"contract": CONTRACT, "url": f"{fbase}/gated", "slice_id": sid_b, "account": bob_form})
    assert open_b.status_code == 200 and "BETA-7731" in open_b.json()["content"]


def test_js_shell_soft404_ratelimit_and_redirect_ssrf(engine):
    base = engine["base"]
    fbase = engine["fixture"].base_url

    # JS shell rendered via Playwright
    r_spa = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/spa", "query": "pump trips thermal relay"})
    assert r_spa.status_code == 200 and r_spa.json()["outline"]
    o_spa = _post(base, "/open", {"contract": CONTRACT, "url": f"{fbase}/spa", "slice_id": r_spa.json()["outline"][0]["slice_id"]})
    assert "TR-204" in o_spa.json()["content"]

    # Soft 404
    r_404 = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/soft404", "query": "anything"})
    assert r_404.status_code == 200 and any(w["code"] == "not_found" for w in r_404.json()["warnings"])

    # 429 retry recovers transparently
    r_rl = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/ratelimit", "query": "recovered"})
    assert r_rl.status_code == 200 and r_rl.json()["outline"]

    # Redirect to metadata IP 169.254.169.254 MUST be blocked
    r_ssrf = _post(base, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/redirect-to-meta", "query": "meta"})
    assert r_ssrf.status_code == 403 and r_ssrf.json()["error"]["code"] == "blocked"


def test_immutable_snapshot_after_page_change_and_restart(fixture_srv: FixtureServer):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db_path = Path(tmp) / "persist.db"
        fbase = fixture_srv.base_url
        fixture_srv.state.version_counter = 1

        # Start server v1
        p1 = _free_port()
        b1 = f"http://127.0.0.1:{p1}"
        proc1 = _start_engine(p1, db_path)
        try:
            _wait_ready(b1)
            r1 = _post(b1, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/mutable", "query": "sensor value"})
            assert r1.status_code == 200
            sid_v1 = r1.json()["outline"][0]["slice_id"]
            # Mutate fixture page to version 2 & sleep past 1s TTL
            fixture_srv.state.version_counter = 2
            time.sleep(1.2)
            r2 = _post(b1, "/inspect", {"contract": CONTRACT, "url": f"{fbase}/mutable", "query": "sensor value"})
            sid_v2 = r2.json()["outline"][0]["slice_id"]
            assert sid_v1 != sid_v2
        finally:
            proc1.terminate()
            proc1.wait(timeout=8)

        # Restart server on same DB -> BOTH sid_v1 and sid_v2 MUST remain immutable & readable!
        p2 = _free_port()
        b2 = f"http://127.0.0.1:{p2}"
        proc2 = _start_engine(p2, db_path)
        try:
            _wait_ready(b2)
            o1 = _post(b2, "/open", {"contract": CONTRACT, "url": f"{fbase}/mutable", "slice_id": sid_v1}).json()
            o2 = _post(b2, "/open", {"contract": CONTRACT, "url": f"{fbase}/mutable", "slice_id": sid_v2}).json()
            assert "VERSION-1" in o1["content"]
            assert "VERSION-2" in o2["content"]
        finally:
            proc2.terminate()
            proc2.wait(timeout=8)


def test_error_envelope_no_detail_wrapper_and_no_secret_leak(engine):
    base = engine["base"]
    fbase = engine["fixture"].base_url

    # Malformed JSON
    r_bad = httpx.post(f"{base}/find", content=b"{not-json", headers={"Content-Type": "application/json"}, timeout=10.0)
    assert r_bad.status_code == 400
    assert "error" in r_bad.json() and "detail" not in r_bad.json()
    assert r_bad.json()["error"]["code"] == "unsupported"

    # Invalid account error must never echo password/cookie
    r_val = _post(base, "/find", {"contract": "wrong/1", "query": "q", "role": None, "freshness": None, "account": {"username": "u1", "password": "LEAK_TEST_PW_12345", "login_url": "", "cookie": "LEAK_COOKIE_999"}})
    assert "LEAK_TEST_PW_12345" not in r_val.text
    assert "LEAK_COOKIE_999" not in r_val.text
    assert "error" in r_val.json()

    # Unknown slice -> documented not_found error
    r_nf = _post(base, "/open", {"contract": CONTRACT, "url": f"{fbase}/handbook", "slice_id": "does-not-exist-999"})
    assert r_nf.status_code == 404
    assert r_nf.json()["error"]["code"] == "not_found"


@pytest.mark.asyncio
async def test_concurrent_interleaved_requests(engine):
    base = engine["base"]
    fbase = engine["fixture"].base_url
    async with httpx.AsyncClient(timeout=20.0) as client:
        tasks = [
            client.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/financial", "query": "total assets"}),
            client.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/long", "query": "capital reserve"}),
            client.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/injection", "query": "deadline"}),
            client.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/temporal", "query": "2026 deposit cap"}),
            client.post(f"{base}/find", json={"contract": CONTRACT, "query": "Cobalt", "role": "finance", "freshness": None, "source": {"search_url": f"{fbase}/search-json"}}),
        ] * 2
        responses = await asyncio.gather(*tasks)
    assert all(r.status_code == 200 for r in responses)
    for r in responses:
        assert len(r.content) <= 65_536
        json.loads(r.content.decode("utf-8"))
