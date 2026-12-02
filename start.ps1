# Opens the photo sorter at http://127.0.0.1:8765 on Windows. Safe to run again: if it's already running it just opens the page.
#   powershell -ExecutionPolicy Bypass -File .\start.ps1          your photos
#   powershell -ExecutionPolicy Bypass -File .\start.ps1 -Demo    a fake camera roll, to see what it looks like
param([switch]$Demo)
Set-Location $PSScriptRoot
$port = if ($env:PORT) { $env:PORT } else { "8765" }
$url = "http://127.0.0.1:$port/"
if ($Demo) { $url = "${url}?demo" }

try {
    Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 "http://127.0.0.1:$port/api/state" | Out-Null
    Write-Host "Photo sorter is already running."
    Start-Process $url
    exit 0
} catch {}

if (-not (Test-Path .\.venv\Scripts\python.exe)) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File .\setup.ps1
    if ($LASTEXITCODE -ne 0) { exit 1 }
}
if ($Demo -and -not (Test-Path .\dashboard\demo\mini\0.jpg)) { & .\.venv\Scripts\python.exe scripts\demo.py }

$env:PORT = $port
$env:PYTHONUTF8 = "1"   # photo names with any letters
$env:PYTHONIOENCODING = "utf-8"
Start-Job -ScriptBlock { param($u) Start-Sleep 1; Start-Process $u } -ArgumentList $url | Out-Null
& .\.venv\Scripts\python.exe scripts\server.py
