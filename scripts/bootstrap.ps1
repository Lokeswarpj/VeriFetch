# Idempotent Windows bootstrap for VeriFetch AI
[CmdletBinding()]
param(
    [switch]$SkipBrowser
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== VeriFetch AI Bootstrap (Windows) ==="
$Changed = $false

# 1. Verify Python 3.12 (or 3.11+)
$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Host "[INSTALL] Creating .venv with Python 3.12..."
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        uv venv --python 3.12 .venv
    } elseif (Get-Command py -ErrorAction SilentlyContinue) {
        py -3.12 -m venv .venv
    } else {
        throw "Neither uv nor py -3.12 found. Install Python 3.12 or uv."
    }
    $Changed = $true
} else {
    $ver = & $VenvPy -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"
    Write-Host "[PRESENT] .venv already exists (Python $ver)"
}

# 2. Verify required Python imports; install only if missing/mismatched
$ErrorActionPreference = 'Continue'
$ImportCheck = & $VenvPy -c "import fastapi, uvicorn, pydantic, httpx, bs4, lxml, pymupdf, rank_bm25, playwright, dotenv, trafilatura, pytest, pytest_asyncio, respx; print('OK')" 2>$null
$ErrorActionPreference = 'Stop'
if ($ImportCheck -ne 'OK') {
    Write-Host "[INSTALL] Installing pinned packages from requirements.lock / pyproject.toml..."
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        if (Test-Path "requirements.lock") {
            uv pip install --python $VenvPy -r requirements.lock
        } else {
            uv pip install --python $VenvPy -e ".[dev]"
        }
    } else {
        if (Test-Path "requirements.lock") {
            & $VenvPy -m pip install -r requirements.lock
        } else {
            & $VenvPy -m pip install -e ".[dev]"
        }
    }
    $Changed = $true
} else {
    Write-Host "[PRESENT] All Python packages already installed and importable"
}

# 3. Ensure directories exist (idempotent, non-destructive)
foreach ($dir in @("data", "data\cache", "logs", "eval\runs")) {
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $Changed = $true
    }
}

# 4. Preserve existing .env; create only if missing
if (-not (Test-Path ".env") -and (Test-Path ".env.example")) {
    Copy-Item ".env.example" ".env"
    Write-Host "[CREATED] .env from .env.example (edit locally if adding API keys)"
    $Changed = $true
} elseif (Test-Path ".env") {
    Write-Host "[PRESENT] Existing .env preserved"
}

# 5. Idempotent SQLite initialization
& $VenvPy -c "from app.storage import SnapshotStore; from app.config import load_settings; s = load_settings(); SnapshotStore(s.db_path).init_schema(); print('[OK] SQLite schema current')"

# 6. Check Playwright Chromium launch; install only if missing/unusable
if (-not $SkipBrowser) {
    $ErrorActionPreference = 'Continue'
    $BrowserOk = & $VenvPy -c "from playwright.sync_api import sync_playwright; p = sync_playwright().start(); b = p.chromium.launch(headless=True); b.close(); p.stop(); print('OK')" 2>$null
    $ErrorActionPreference = 'Stop'
    if ($BrowserOk -ne 'OK') {
        Write-Host "[INSTALL] Installing Playwright Chromium..."
        & $VenvPy -m playwright install chromium
        $Changed = $true
    } else {
        Write-Host "[PRESENT] Playwright Chromium launches and closes cleanly"
    }
}

# 7. Run doctor
Write-Host "=== Running Doctor ==="
$DoctorArgs = @("scripts\doctor.py")
if ($SkipBrowser) { $DoctorArgs += "--skip-browser" }
& $VenvPy @DoctorArgs
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if ($Changed) {
    Write-Host "=== Bootstrap complete (changes applied) ==="
} else {
    Write-Host "=== Bootstrap complete (idempotent: no changes needed) ==="
}
