# One-time setup for Windows (PowerShell): Python venv, dependencies, model files, frontend packages, .env.
# Run from the repo folder:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$py = if (Get-Command py -ErrorAction SilentlyContinue) { "py" } else { "python" }
& $py -c "import sys; v=sys.version_info; assert (3,10)<=v[:2]<=(3,13), f'Python 3.10-3.13 required, found {v.major}.{v.minor}'"
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw "Node.js 20+ is required: https://nodejs.org" }

Write-Host "==> Python virtual environment (.venv)"
if (-not (Test-Path .venv)) { & $py -m venv .venv }
$venvPy = ".\.venv\Scripts\python.exe"
& $venvPy -m pip install --upgrade pip | Out-Null
& $venvPy -m pip install -r requirements-dev.txt

Write-Host "==> Downloading voice models (VAD, turn detector)"
try { & $venvPy -m livekit.agents download-files } catch { Write-Host "   (model download failed; they will download on first call)" }

Write-Host "==> Frontend packages"
Push-Location frontend; npm install --no-audit --no-fund; Pop-Location

if (-not (Test-Path .env)) {
  Write-Host "==> Creating .env with fresh random secrets"
  & $venvPy -c "import secrets,pathlib; t=pathlib.Path('.env.example').read_text(); t=t.replace('AGENT_API_KEY=dev-agent-key-change-me','AGENT_API_KEY='+secrets.token_urlsafe(32)).replace('DATA_ENCRYPTION_SECRET=dev-data-secret-change-me','DATA_ENCRYPTION_SECRET='+secrets.token_urlsafe(32)); pathlib.Path('.env').write_text(t)"
}

Write-Host ""
Write-Host "Setup done. Next:"
Write-Host "  1. Put your keys in .env (see README, 'Get your free keys')"
Write-Host "  2. .\.venv\Scripts\python.exe scripts\check_keys.py"
Write-Host "  3. powershell -ExecutionPolicy Bypass -File scripts\dev.ps1   then open http://localhost:3000"
