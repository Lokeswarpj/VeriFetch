"""Unified test & evaluation runner for VeriFetch AI."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_step(label: str, cmd: list[str]) -> tuple[bool, float, str]:
    start = time.perf_counter()
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
    elapsed = time.perf_counter() - start
    output = (res.stdout + "\n" + res.stderr).strip()
    print(f"\n=== {label} ({elapsed:.2f}s) [rc={res.returncode}] ===")
    print(output)
    return res.returncode == 0, elapsed, output


def main() -> int:
    py = sys.executable
    include_live = "--live" in sys.argv
    steps: list[tuple[str, list[str]]] = [
        ("Ruff lint", [py, "-m", "ruff", "check", "app", "server.py", "scripts", "tests", "eval"]),
        (
            "Pytest (offline: unit + integration + adversarial + heldout)",
            [py, "-m", "pytest", "-m", "not live", "-v"],
        ),
    ]
    if include_live:
        steps.append(("Pytest (live web)", [py, "-m", "pytest", "-m", "live", "-v"]))

    eval_script = ROOT / "eval" / "local_benchmark.py"
    if eval_script.exists():
        steps.append(("Local mimic benchmark", [py, str(eval_script)]))

    summary = []
    all_ok = True
    for label, cmd in steps:
        ok, elapsed, _ = run_step(label, cmd)
        summary.append({"step": label, "ok": ok, "seconds": round(elapsed, 2)})
        if not ok:
            all_ok = False

    out_dir = ROOT / "eval" / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "latest_test_all.json").write_text(
        json.dumps({"ok": all_ok, "steps": summary}, indent=2), encoding="utf-8"
    )
    print("\n=== SUMMARY ===")
    for item in summary:
        print(f"  [{'PASS' if item['ok'] else 'FAIL'}] {item['step']} ({item['seconds']}s)")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
