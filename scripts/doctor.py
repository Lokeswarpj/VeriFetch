"""Prerequisite and environment diagnostics for VeriFetch AI."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXPECTED_RUNNER_SHA256 = "5BF5F8FD7E2EDB127A944A6E6DB51AFA4CF689E4E47990A61598F1708CEA298C"
REQUIRED_IMPORTS = [
    "fastapi",
    "uvicorn",
    "pydantic",
    "httpx",
    "bs4",
    "lxml",
    "pymupdf",
    "rank_bm25",
    "playwright",
    "dotenv",
]
OPTIONAL_IMPORTS = ["trafilatura", "pytest", "pytest_asyncio", "respx", "ruff"]


def _run(cmd: list[str], timeout: int = 15) -> tuple[int, str]:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        out = (res.stdout or res.stderr).strip().splitlines()
        return res.returncode, (out[0] if out else "")
    except Exception as exc:
        return 1, str(exc)


def _check_port(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) != 0


def _check_chromium() -> tuple[str, str]:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ver = browser.version
            browser.close()
        return "PRESENT", f"Chromium {ver} launched & closed cleanly"
    except Exception as exc:
        return "BLOCKED", f"Playwright Chromium unavailable: {exc} (run: python -m playwright install chromium)"


def _check_runner() -> tuple[str, str]:
    runner = ROOT / "run-benchmark.sh"
    if not runner.exists():
        return "BLOCKED", "run-benchmark.sh missing in repo root (copy from official guide)"
    sha = hashlib.sha256(runner.read_bytes()).hexdigest().upper()
    if sha == EXPECTED_RUNNER_SHA256:
        return "PRESENT", f"Unmodified run-benchmark.sh (SHA-256 verified: {sha[:12]}...)"
    return "BLOCKED", f"run-benchmark.sh SHA-256 mismatch: {sha} != {EXPECTED_RUNNER_SHA256}"


def _check_bash_runner_features(bash_path: str | None) -> tuple[str, str]:
    if not bash_path:
        return "BLOCKED", "bash not found on PATH (install Git for Windows or WSL)"
    rc, ver = _run([bash_path, "--version"])
    if rc != 0:
        return "BLOCKED", f"bash failed: {ver}"
    # Check /dev/tcp syntax support using bash -n (does not open external socket)
    rc2, out2 = _run([bash_path, "-n", str(ROOT / "run-benchmark.sh")]) if (ROOT / "run-benchmark.sh").exists() else (0, "ok")
    if rc2 != 0:
        return "BLOCKED", f"run-benchmark.sh syntax check failed: {out2}"
    return "PRESENT", f"{bash_path} ({ver})"


def main() -> int:
    as_json = "--json" in sys.argv
    skip_browser = "--skip-browser" in sys.argv
    port = int(os.environ.get("PORT", "8787"))

    checks: list[dict[str, str | bool]] = []

    def add(name: str, status: str, detail: str, mandatory: bool = True) -> None:
        checks.append({"name": name, "status": status, "detail": detail, "mandatory": mandatory})

    # Git
    git_path = shutil.which("git")
    if git_path:
        rc, ver = _run([git_path, "--version"])
        add("git", "PRESENT" if rc == 0 else "BLOCKED", f"{git_path} ({ver})")
    else:
        add("git", "BLOCKED", "git not found on PATH")

    # Python
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 11)
    add("python", "PRESENT" if py_ok else "BLOCKED", f"{sys.executable} (Python {py_ver})")

    # uv / pip
    uv_path = shutil.which("uv")
    if uv_path:
        rc, ver = _run([uv_path, "--version"])
        add("uv", "PRESENT" if rc == 0 else "BLOCKED", f"{uv_path} ({ver})", mandatory=False)
    else:
        add("uv", "BLOCKED", "uv not found (optional; pip fallback works)", mandatory=False)

    # Node >= 22
    node_path = shutil.which("node")
    if node_path:
        rc, ver = _run([node_path, "-v"])
        m = re.match(r"v?(\d+)", ver)
        major = int(m.group(1)) if m else 0
        add(
            "node>=22",
            "PRESENT" if rc == 0 and major >= 22 else "BLOCKED",
            f"{node_path} ({ver})" + ("" if major >= 22 else " — Node 22+ required by run-benchmark.sh"),
        )
    else:
        add("node>=22", "BLOCKED", "node not found on PATH (install Node.js 22+)")

    # Bash
    bash_path = shutil.which("bash")
    st, det = _check_bash_runner_features(bash_path)
    add("bash", st, det)

    # Imports
    missing_req = []
    for mod in REQUIRED_IMPORTS:
        try:
            importlib.import_module(mod)
        except Exception as exc:
            missing_req.append(f"{mod} ({exc})")
    add(
        "python_deps",
        "PRESENT" if not missing_req else "BLOCKED",
        "All required packages importable" if not missing_req else "Missing: " + ", ".join(missing_req),
    )

    missing_opt = []
    for mod in OPTIONAL_IMPORTS:
        try:
            importlib.import_module(mod)
        except Exception:
            if mod == "ruff" and shutil.which("ruff"):
                continue
            missing_opt.append(mod)
    add(
        "optional_deps",
        "PRESENT" if not missing_opt else "BLOCKED",
        "All optional/dev packages present" if not missing_opt else "Missing optional: " + ", ".join(missing_opt),
        mandatory=False,
    )

    # SQLite
    try:
        db_dir = ROOT / "data"
        db_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(":memory:")
        ver = conn.execute("select sqlite_version()").fetchone()[0]
        conn.close()
        add("sqlite", "PRESENT", f"SQLite {ver} ready")
    except Exception as exc:
        add("sqlite", "BLOCKED", str(exc))

    # Port
    add(
        f"port_{port}",
        "PRESENT" if _check_port(port) else "BLOCKED",
        f"127.0.0.1:{port} is free" if _check_port(port) else f"127.0.0.1:{port} already in use",
        mandatory=False,
    )

    # Official runner
    st, det = _check_runner()
    add("run-benchmark.sh", st, det)

    # Browser
    if skip_browser:
        add("chromium", "SKIPPED", "Skipped via --skip-browser", mandatory=False)
    else:
        st, det = _check_chromium()
        add("chromium", st, det, mandatory=False)

    # Disk space
    usage = shutil.disk_usage(ROOT)
    free_gb = usage.free / (1024**3)
    add("disk", "PRESENT" if free_gb >= 1.0 else "BLOCKED", f"{free_gb:.1f} GiB free on {ROOT.anchor}", mandatory=False)

    # Env keys (redacted!)
    has_search_key = bool(os.environ.get("SEARCH_API_KEY"))
    has_llm_key = bool(os.environ.get("GEMINI_API_KEY"))
    add(
        "optional_keys",
        "PRESENT",
        f"SEARCH_API_KEY={'set' if has_search_key else 'unset (zero-key public fallback)'}, "
        f"GEMINI_API_KEY={'set' if has_llm_key else 'unset (LLM disabled)'}",
        mandatory=False,
    )

    mandatory_failed = any(c["mandatory"] and c["status"] == "BLOCKED" for c in checks)

    if as_json:
        print(json.dumps({"ok": not mandatory_failed, "checks": checks}, indent=2))
    else:
        for c in checks:
            tag = "REQ" if c["mandatory"] else "OPT"
            print(f"[{c['status']:9s}] ({tag}) {c['name']:18s} {c['detail']}")
        print("RESULT:", "FAIL" if mandatory_failed else "PASS")

    return 1 if mandatory_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
