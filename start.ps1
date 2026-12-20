$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    Write-Host "[ERROR] Backend venv python not found: $VenvPython" -ForegroundColor Red
    Read-Host "Press Enter to exit"
    exit 1
}

Write-Host "[pcb-noise-sim] Starting backend (port 8000) and frontend (port 5173)..." -ForegroundColor Cyan

Start-Process -FilePath "powershell.exe" `
    -WorkingDirectory $BackendDir `
    -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-Command", "& '$VenvPython' -m uvicorn app.main:app --reload --port 8000")

Start-Process -FilePath "powershell.exe" `
    -WorkingDirectory $FrontendDir `
    -ArgumentList @("-NoExit", "-ExecutionPolicy", "Bypass", "-Command", "npm run dev")

Write-Host "Waiting for servers to become ready..." -ForegroundColor Gray
$backendOk = $false
$frontendOk = $false
for ($i = 0; $i -lt 15; $i++) {
    Start-Sleep -Seconds 1
    if (-not $backendOk) {
        try {
            Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -UseBasicParsing -TimeoutSec 1 | Out-Null
            $backendOk = $true
        } catch {}
    }
    if (-not $frontendOk) {
        try {
            Invoke-WebRequest -Uri "http://127.0.0.1:5173/" -UseBasicParsing -TimeoutSec 1 | Out-Null
            $frontendOk = $true
        } catch {}
    }
    if ($backendOk -and $frontendOk) {
        break
    }
}

Start-Process "http://localhost:5173/"
Write-Host "Done! Opened http://localhost:5173/ (close the two server windows to stop)." -ForegroundColor Green
