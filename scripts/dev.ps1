# Starts the clinic API, the voice agent and the web app, each in its own window.
# Close the windows (or press Ctrl+C in each) to stop.
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location $root
if (-not (Test-Path .env)) { throw "No .env found. Run scripts\setup.ps1 first." }
$py = Join-Path $root ".venv\Scripts\python.exe"

Write-Host "==> Clinic API     http://localhost:8000  (docs at /docs)"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$root'; & '$py' -m uvicorn clinic_api.main:app --port 8000"

for ($i = 0; $i -lt 40; $i++) {
  try { Invoke-WebRequest -UseBasicParsing http://localhost:8000/health -TimeoutSec 1 | Out-Null; break } catch { Start-Sleep -Milliseconds 500 }
}

Write-Host "==> Voice agent    (LiveKit worker)"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$root'; & '$py' -m voice_agent dev"

Write-Host "==> Web app        http://localhost:3000"
Start-Process powershell -ArgumentList "-NoExit", "-Command", "Set-Location '$root\frontend'; npm run dev"

Start-Sleep -Seconds 6
Start-Process "http://localhost:3000"
