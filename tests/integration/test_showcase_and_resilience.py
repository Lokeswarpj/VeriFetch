"""Integration tests for Technical Showcase UI/API, resilience, byte limits & malformed input handling."""

from __future__ import annotations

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


@pytest.fixture(scope="module")
def live_engine():
    with FixtureServer() as f_srv, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        port = _free_port()
        base = f"http://127.0.0.1:{port}"
        env = dict(os.environ)
        env.update(
            {
                "PORT": str(port),
                "HOST": "127.0.0.1",
                "DB_PATH": str(Path(tmp) / "sc.db"),
                "ALLOW_LOCAL_FIXTURE_HOSTS": "127.0.0.1",
                "BROWSER_ENABLED": "false",
            }
        )
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--port", str(port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                try:
                    if httpx.get(f"{base}/health", timeout=1.0).status_code == 200:
                        break
                except Exception:
                    pass
                time.sleep(0.1)
            yield {"base": base, "fixture": f_srv}
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_showcase_html_and_live_analyze_api(live_engine):
    base = live_engine["base"]
    rh = httpx.get(f"{base}/showcase", timeout=10.0)
    assert rh.status_code == 200 and "Evidence Intelligence Showcase" in rh.text

    html = """
    <html><head><title>Cobalt Test Report</title></head><body><main>
      <p>Dollars in millions.</p>
      <table><tr><th>Metric</th><th>2024</th><th>2023</th></tr>
      <tr><td>Deferred tax assets</td><td>215.3</td><td>189.0</td></tr>
      <tr><td>Net FX loss</td><td>(47.8)</td><td>(12.4)</td></tr></table>
    </main></body></html>
    """
    ra = httpx.post(
        f"{base}/api/showcase/analyze",
        json={"query": "deferred tax assets 2023", "claim": "Deferred tax assets were 189.0 million in 2023", "raw_html": html, "role": "finance"},
        timeout=15.0,
    )
    assert ra.status_code == 200
    data = ra.json()
    assert data["graph"]["stats"]["structural_edges"] > 0
    assert data["capsule"]["tokens"] > 0
    assert data["verification"]["verdict"] == "SUPPORTED"
    assert data["metrics"]["total_ms"] >= 0


def test_resilience_malformed_url_and_missing_query_and_contract_purity(live_engine):
    base = live_engine["base"]
    fbase = live_engine["fixture"].base_url

    # Showcase missing query -> documented error envelope
    rb = httpx.post(f"{base}/api/showcase/analyze", json={"raw_html": "<p>x</p>"}, timeout=10.0)
    assert rb.status_code == 400 and rb.json()["error"]["code"] == "unsupported"

    # Official /inspect -> /open MUST contain zero undocumented extra fields
    ri = httpx.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/financial", "query": "deferred tax assets 2023"}, timeout=15.0)
    assert ri.status_code == 200 and len(ri.content) <= 65_536
    assert set(ri.json().keys()) == {"outline", "warnings"}
    sid = ri.json()["outline"][0]["slice_id"]
    assert set(ri.json()["outline"][0].keys()) == {"slice_id", "kind", "title", "tokens"}

    ro = httpx.post(f"{base}/open", json={"contract": CONTRACT, "url": f"{fbase}/financial", "slice_id": sid}, timeout=15.0)
    assert ro.status_code == 200 and len(ro.content) <= 262_144
    assert set(ro.json().keys()) == {"slice_id", "kind", "content", "date", "warnings"}

    # Browser disabled graceful fallback on JS shell
    rj = httpx.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/spa", "query": "pump"}, timeout=15.0)
    assert rj.status_code == 200 and "warnings" in rj.json()
