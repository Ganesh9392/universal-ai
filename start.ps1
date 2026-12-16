# One-command local start (Windows PowerShell 5.1+).
# First run: creates the Python venv, installs backend and frontend dependencies, and creates backend/.env.
# Every run: starts the backend (new window) and the frontend (this window), then opens the browser.
# Usage: .\start.cmd   (or: powershell -ExecutionPolicy Bypass -File start.ps1 [-SkipKeyPrompt] [-NoBrowser])
param([switch]$SkipKeyPrompt, [switch]$NoBrowser)
$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
$Backend = Join-Path $Root "backend"
$Frontend = Join-Path $Root "frontend"
$BackendPort = if ($env:BACKEND_PORT) { $env:BACKEND_PORT } else { "8000" }
$FrontendPort = if ($env:FRONTEND_PORT) { $env:FRONTEND_PORT } else { "5173" }

function Write-Step($msg) { Write-Host "==> $msg" -ForegroundColor Cyan }
function Stop-WithError($msg) { Write-Host "ERROR: $msg" -ForegroundColor Red; exit 1 }

# --- 1. Find Python 3.12+ ---------------------------------------------------
$Py = $null
foreach ($cand in @(@("py", "-3"), @("python"), @("python3"))) {
    try {
        $exe = $cand[0]; $pre = @($cand | Select-Object -Skip 1)
        $ok = & $exe @pre -c "import sys; print(sys.version_info >= (3, 12))" 2>$null
        if ($ok -eq "True") { $Py = $cand; break }
    } catch {}
}
if (-not $Py) { Stop-WithError "Python 3.12 or newer is required. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH')." }

# --- 2. Check Node 20+ --------------------------------------------------------
try { $nodeMajor = [int]((& node -p "process.versions.node.split('.')[0]") 2>$null) } catch { $nodeMajor = 0 }
if ($nodeMajor -lt 20) { Stop-WithError "Node.js 20 or newer is required. Install the LTS version from https://nodejs.org/." }

# --- 3. Backend virtual environment and dependencies -------------------------
$VenvPy = Join-Path $Backend ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Step "Creating Python virtual environment (backend\.venv)"
    $exe = $Py[0]; $pre = @($Py | Select-Object -Skip 1)
    & $exe @pre -m venv (Join-Path $Backend ".venv")
    if ($LASTEXITCODE -ne 0) { Stop-WithError "Could not create the virtual environment." }
}
$Req = Join-Path $Backend "requirements.txt"
$Stamp = Join-Path $Backend ".venv\requirements.sha256"
$ReqHash = (Get-FileHash $Req -Algorithm SHA256).Hash
if (-not (Test-Path $Stamp) -or (Get-Content $Stamp -Raw).Trim() -ne $ReqHash) {
    Write-Step "Installing backend dependencies (first run takes a few minutes)"
    & $VenvPy -m pip install --disable-pip-version-check -q --upgrade pip
    & $VenvPy -m pip install --disable-pip-version-check -q -r $Req
    if ($LASTEXITCODE -ne 0) { Stop-WithError "Backend dependency installation failed." }
    Set-Content -Path $Stamp -Value $ReqHash -Encoding ascii
}

# --- 4. backend/.env (git-ignored; holds your own key) -----------------------
$EnvFile = Join-Path $Backend ".env"
if (-not (Test-Path $EnvFile)) {
    $key = ""
    if (-not $SkipKeyPrompt) {
        Write-Host ""
        Write-Host "Optional: paste a Groq API key to use an LLM (free key: https://console.groq.com/keys)."
        Write-Host "Press Enter to skip; the built-in rules engine is used instead. You can add it later in backend\.env."
        $key = (Read-Host "Groq API key").Trim()
    }
    $lines = @(
        "# Local settings. This file is git-ignored: never commit it.",
        "HOSTED_LLM_API_KEY=$key",
        "HOSTED_LLM_BASE_URL=https://api.groq.com/openai/v1",
        "HOSTED_LLM_MODEL=openai/gpt-oss-120b",
        "ANTHROPIC_API_KEY="
    )
    [System.IO.File]::WriteAllLines($EnvFile, $lines)   # UTF-8 without BOM
    Write-Step "Created backend\.env"
}

# --- 5. Frontend dependencies ------------------------------------------------
$Lock = Join-Path $Frontend "package-lock.json"
$NodeStamp = Join-Path $Frontend "node_modules\.lock.sha256"
$LockHash = (Get-FileHash $Lock -Algorithm SHA256).Hash
if (-not (Test-Path $NodeStamp) -or (Get-Content $NodeStamp -Raw).Trim() -ne $LockHash) {
    Write-Step "Installing frontend dependencies"
    Push-Location $Frontend
    try { & npm ci --no-audit --no-fund; $code = $LASTEXITCODE } finally { Pop-Location }
    if ($code -ne 0) { Stop-WithError "Frontend dependency installation failed." }
    Set-Content -Path $NodeStamp -Value $LockHash -Encoding ascii
}

# --- 6. Start backend (separate window) ----------------------------------------
foreach ($port in @($BackendPort, $FrontendPort)) {
    if (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue) {
        Stop-WithError "Port $port is already in use. Close the program using it (maybe an earlier run) and try again."
    }
}
Write-Step "Starting backend on http://127.0.0.1:$BackendPort (separate window; close it to stop the backend)"
$backendCmd = "Set-Location '$Backend'; `$host.UI.RawUI.WindowTitle = 'Meridian backend'; & '$VenvPy' -m uvicorn app.main:app --host 127.0.0.1 --port $BackendPort"
$BackendProc = Start-Process powershell -ArgumentList "-NoProfile", "-NoExit", "-Command", $backendCmd -PassThru

$healthy = $false
for ($i = 0; $i -lt 90; $i++) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:$BackendPort/api/v1/health/live"
        if ($r.StatusCode -eq 200) { $healthy = $true; break }
    } catch {}
    if ($BackendProc.HasExited) { break }
    Start-Sleep -Seconds 1
}
if (-not $healthy) { Stop-WithError "The backend did not start. Check the backend window for the error." }

# --- 7. Start frontend (this window) ----------------------------------------
$Url = "http://127.0.0.1:$FrontendPort"
Write-Host ""
Write-Host "Open $Url  - sign in as admin (or ops, clinician, archivist, viewer) with password ChangeMe!123" -ForegroundColor Green
Write-Host "Press Ctrl+C here to stop the frontend, and close the backend window to stop the backend."
Write-Host ""
if (-not $NoBrowser) { Start-Job -ScriptBlock { param($u) Start-Sleep 3; Start-Process $u } -ArgumentList $Url | Out-Null }
$env:VITE_BACKEND_URL = "http://127.0.0.1:$BackendPort"
Set-Location $Frontend
& npx vite --host 127.0.0.1 --port $FrontendPort --strictPort
