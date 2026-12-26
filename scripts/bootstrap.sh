#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

SKIP_BROWSER="${SKIP_BROWSER:-0}"
CHANGED=0

if [[ -x ".venv/bin/python" ]]; then
  VENV_PY=".venv/bin/python"
elif [[ -x ".venv/Scripts/python.exe" ]]; then
  VENV_PY=".venv/Scripts/python.exe"
else
  VENV_PY=""
fi

if [[ -z "$VENV_PY" ]]; then
  echo "[INSTALL] Creating .venv with Python 3.12..."
  if command -v uv >/dev/null 2>&1; then
    uv venv --python 3.12 .venv
  else
    python3 -m venv .venv
  fi
  CHANGED=1
  if [[ -x ".venv/bin/python" ]]; then VENV_PY=".venv/bin/python"; else VENV_PY=".venv/Scripts/python.exe"; fi
else
  echo "[PRESENT] .venv already exists"
fi

if ! "$VENV_PY" -c "import fastapi, uvicorn, pydantic, httpx, bs4, lxml, pymupdf, rank_bm25, playwright, dotenv, trafilatura, pytest, pytest_asyncio, respx" >/dev/null 2>&1; then
  echo "[INSTALL] Installing pinned packages..."
  if command -v uv >/dev/null 2>&1 && [[ -f requirements.lock ]]; then
    uv pip install --python "$VENV_PY" -r requirements.lock
  elif [[ -f requirements.lock ]]; then
    "$VENV_PY" -m pip install -r requirements.lock
  else
    "$VENV_PY" -m pip install -e ".[dev]"
  fi
  CHANGED=1
else
  echo "[PRESENT] All Python packages already installed and importable"
fi

mkdir -p data data/cache logs eval/runs

if [[ ! -f .env && -f .env.example ]]; then
  cp .env.example .env
  echo "[CREATED] .env from .env.example"
  CHANGED=1
fi

"$VENV_PY" -c "from app.storage import SnapshotStore; from app.config import load_settings; SnapshotStore(load_settings().db_path).init_schema(); print('[OK] SQLite schema current')"

if [[ "$SKIP_BROWSER" != "1" ]]; then
  if ! "$VENV_PY" -c "from playwright.sync_api import sync_playwright; p = sync_playwright().start(); b = p.chromium.launch(headless=True); b.close(); p.stop()" >/dev/null 2>&1; then
    echo "[INSTALL] Installing Playwright Chromium..."
    "$VENV_PY" -m playwright install chromium
    CHANGED=1
  else
    echo "[PRESENT] Playwright Chromium launches and closes cleanly"
  fi
fi

DOCTOR_ARGS=()
[[ "$SKIP_BROWSER" == "1" ]] && DOCTOR_ARGS+=(--skip-browser)
"$VENV_PY" scripts/doctor.py "${DOCTOR_ARGS[@]}"

if [[ "$CHANGED" == "1" ]]; then
  echo "=== Bootstrap complete (changes applied) ==="
else
  echo "=== Bootstrap complete (idempotent: no changes needed) ==="
fi
