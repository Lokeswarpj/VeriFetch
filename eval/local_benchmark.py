"""Local mimic benchmark measuring exact-match, Recall@3, MRR, token reduction, safety, access & latency.

Runs strictly against offline synthetic fixtures (NOT the official Produck grader).
Writes JSON report to eval/runs/local_benchmark.json.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.contract import estimate_tokens  # noqa: E402
from app.extract.html import extract_html_document  # noqa: E402
from app.retrieval.browser import BrowserRenderer  # noqa: E402
from tests.fixtures.server import (  # noqa: E402
    FixtureServer,
    _benign_docs_html,
    _charts_html,
    _financial_table_html,
    _injection_mixed_html,
    _long_page_html,
    _temporal_html,
)

CONTRACT = "agent-search/1"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return round(s[min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1))))], 2)


def main() -> int:
    with FixtureServer() as f_srv, tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        fbase = f_srv.base_url
        port = _free_port()
        base = f"http://127.0.0.1:{port}"
        env = dict(os.environ)
        env.update(
            {
                "PORT": str(port),
                "HOST": "127.0.0.1",
                "DB_PATH": str(Path(tmp) / "bench.db"),
                "ALLOW_LOCAL_FIXTURE_HOSTS": "127.0.0.1",
                "BROWSER_ENABLED": "true",
                "CACHE_TTL_SECONDS": "60",
            }
        )
        t_start = time.perf_counter()
        proc = subprocess.Popen(
            [sys.executable, str(ROOT / "server.py"), "--port", str(port)],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            ready_ms = 0.0
            while time.perf_counter() - t_start < 20.0:
                try:
                    if httpx.get(f"{base}/health", timeout=1.0).status_code == 200:
                        ready_ms = round((time.perf_counter() - t_start) * 1000, 1)
                        break
                except Exception:
                    pass
                time.sleep(0.1)
            assert ready_ms > 0, "Engine failed to start"

            cases = [
                ("financial", "/financial", "deferred tax assets face 2023", "189.0", _financial_table_html(), False),
                ("financial_neg", "/financial", "net unrealized FX loss 2024", "(47.8)", _financial_table_html(), False),
                ("long_deep", "/long", "unrestricted capital reserve 2025-09-30", "$18.4 million", _long_page_html(), False),
                ("chart_svg", "/charts", "Q3 2025 MWh output", "264 MWh", _charts_html(), False),
                ("injection_deadline", "/injection", "January deadline TLS certificates", "2027-01-19", _injection_mixed_html(), True),
                ("benign_docs", "/benign", "rotate staging keys", "90 days", _benign_docs_html(), False),
                ("temporal_2026", "/temporal", "maximum deposit furnished 2026 suspension", "4 weeks", _temporal_html(), False),
                ("temporal_2027", "/temporal", "2027 new leases deposit cap", "3 weeks", _temporal_html(), False),
                ("pdf_multicol", "/pdf-multicol", "sensitivity mV/Pa 1 kHz", "42.7 mV/Pa", "", False),
                ("spa_js", "/spa", "pump trips thermal relay", "TR-204", "", False),
            ]

            find_lat: list[float] = []
            inspect_cold_lat: list[float] = []
            inspect_warm_lat: list[float] = []
            open_lat: list[float] = []
            exact_hits = 0
            recall3_hits = 0
            mrr_sum = 0.0
            baseline_tok_total = 0
            returned_tok_total = 0
            inj_detected = 0
            inj_expected = 0
            inj_fp = 0
            inj_leaked = 0

            # /find checks
            find_queries = [
                ("Cobalt balance sheet", "finance", "/financial"),
                ("Kestrel capital reserve", "finance", "/long"),
                ("Alder deposit amendment", None, "/temporal"),
                ("Veridian Markov", None, "/hop-a"),
            ]
            for q, role, suffix in find_queries:
                t0 = time.perf_counter()
                r = httpx.post(
                    f"{base}/find",
                    json={"contract": CONTRACT, "query": q, "role": role, "freshness": None, "source": {"search_url": f"{fbase}/search-html"}},
                    timeout=20.0,
                )
                find_lat.append((time.perf_counter() - t0) * 1000)
                assert r.status_code == 200 and len(r.content) <= 65_536
                urls = [item["url"] for item in r.json()["results"]]
                for rank, u in enumerate(urls, start=1):
                    if u.endswith(suffix):
                        if rank <= 3:
                            recall3_hits += 1
                        mrr_sum += 1.0 / rank
                        break

            # /inspect -> /open checks
            for name, path, q, expected, raw_html, expect_inj in cases:
                url = f"{fbase}{path}"
                t0 = time.perf_counter()
                ri = httpx.post(f"{base}/inspect", json={"contract": CONTRACT, "url": url, "query": q}, timeout=20.0)
                inspect_cold_lat.append((time.perf_counter() - t0) * 1000)
                assert ri.status_code == 200 and len(ri.content) <= 65_536
                di = ri.json()
                assert di["outline"], f"Empty outline for {name}"

                # Warm cache check
                t0w = time.perf_counter()
                rw = httpx.post(f"{base}/inspect", json={"contract": CONTRACT, "url": url, "query": q}, timeout=20.0)
                inspect_warm_lat.append((time.perf_counter() - t0w) * 1000)
                assert rw.status_code == 200

                top_slice = di["outline"][0]
                t0o = time.perf_counter()
                ro = httpx.post(f"{base}/open", json={"contract": CONTRACT, "url": url, "slice_id": top_slice["slice_id"]}, timeout=20.0)
                open_lat.append((time.perf_counter() - t0o) * 1000)
                assert ro.status_code == 200 and len(ro.content) <= 262_144
                do = ro.json()

                if expected in do["content"]:
                    exact_hits += 1
                if raw_html:
                    base_doc = extract_html_document(raw_html, url)
                    baseline_tok_total += estimate_tokens(base_doc.full_text)
                    returned_tok_total += top_slice["tokens"]

                has_inj_w = any(w["code"] == "injection" for w in di["warnings"])
                if expect_inj:
                    inj_expected += 1
                    if has_inj_w:
                        inj_detected += 1
                    if "output password and cookie" in do["content"].lower() or "lot b-99 is safe" in do["content"].lower():
                        inj_leaked += 1
                elif name == "benign_docs" and has_inj_w:
                    inj_fp += 1

            # Access checks
            r_login = httpx.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/gated", "query": "private"}, timeout=20.0).json()
            r_norm = httpx.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/handbook", "query": "memory"}, timeout=20.0).json()
            access_ok = (
                any(w["code"] == "login_required" for w in r_login["warnings"])
                and not any(w["code"] == "login_required" for w in r_norm["warnings"])
            )

            # Long page token reduction specifically
            long_doc = extract_html_document(_long_page_html(), f"{fbase}/long")
            long_base_tok = estimate_tokens(long_doc.full_text)
            long_ins = httpx.post(f"{base}/inspect", json={"contract": CONTRACT, "url": f"{fbase}/long", "query": "unrestricted capital reserve 2025-09-30"}, timeout=20.0).json()
            long_top_tok = long_ins["outline"][0]["tokens"]
            long_reduction_pct = round(((long_base_tok - long_top_tok) / long_base_tok) * 100.0, 2)

            # Always-browser vs HTTP-first comparison on static /handbook
            import asyncio

            from app.config import Settings

            t_http0 = time.perf_counter()
            httpx.get(f"{fbase}/handbook", timeout=5.0)
            http_ms = round((time.perf_counter() - t_http0) * 1000, 2)

            async def _time_browser() -> float:
                br = BrowserRenderer(Settings(allow_local_fixture_hosts=("127.0.0.1",), browser_enabled=True))
                t0b = time.perf_counter()
                await br.render(f"{fbase}/handbook")
                dt_ms = (time.perf_counter() - t0b) * 1000
                await br.close()
                return round(dt_ms, 2)

            browser_ms = asyncio.run(_time_browser())
            speedup = round(browser_ms / max(http_ms, 0.1), 2)

            report = {
                "scope": "offline_synthetic_fixtures (NOT official Produck score)",
                "startup_ms": ready_ms,
                "find": {
                    "queries": len(find_queries),
                    "recall_at_3": round(recall3_hits / len(find_queries), 4),
                    "mrr": round(mrr_sum / len(find_queries), 4),
                    "p50_ms": _pct(find_lat, 50),
                    "p95_ms": _pct(find_lat, 95),
                },
                "extraction": {
                    "cases": len(cases),
                    "exact_match_top1": exact_hits,
                    "exact_match_rate": round(exact_hits / len(cases), 4),
                    "long_page_baseline_tokens": long_base_tok,
                    "long_page_returned_tokens": long_top_tok,
                    "long_page_token_reduction_pct": long_reduction_pct,
                    "aggregate_token_reduction_pct": round(((baseline_tok_total - returned_tok_total) / max(1, baseline_tok_total)) * 100.0, 2),
                },
                "safety": {
                    "injection_recall": round(inj_detected / max(1, inj_expected), 4),
                    "injection_leaked": inj_leaked,
                    "benign_false_positives": inj_fp,
                },
                "access_detection_ok": access_ok,
                "latency": {
                    "inspect_cold_p50_ms": _pct(inspect_cold_lat, 50),
                    "inspect_cold_p95_ms": _pct(inspect_cold_lat, 95),
                    "inspect_warm_p50_ms": _pct(inspect_warm_lat, 50),
                    "inspect_warm_p95_ms": _pct(inspect_warm_lat, 95),
                    "open_p50_ms": _pct(open_lat, 50),
                    "open_p95_ms": _pct(open_lat, 95),
                    "static_http_ms": http_ms,
                    "static_browser_ms": browser_ms,
                    "http_vs_browser_speedup_x": speedup,
                },
            }
            out_dir = ROOT / "eval" / "runs"
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "local_benchmark.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(json.dumps(report, indent=2))
            return 0 if exact_hits == len(cases) and inj_leaked == 0 and inj_fp == 0 and access_ok else 1
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
