# One-time setup on Windows: checks Python and ffmpeg, installs the 3 Python packages into .venv\
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Find a real Python 3.9+ (the "py" launcher first; "python" can be the Microsoft Store placeholder)
$py = $null
foreach ($cand in @(@("py", "-3"), @("python"), @("python3"))) {
    $exe = $cand[0]; $rest = @($cand | Select-Object -Skip 1)
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    try { $ok = & $exe @rest -c "import sys; print(sys.version_info >= (3, 9))" 2>$null } catch { $ok = $null }
    if ($ok -eq "True") { $py = $cand; break }
}
if (-not $py) {
    Write-Host "Python 3.9 or newer is missing. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again."
    exit 1
}
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "Note: ffmpeg is not installed, so videos get grey previews."
    Write-Host "      To add it: winget install Gyan.FFmpeg   (then open a new terminal)"
}

$exe = $py[0]; $rest = @($py | Select-Object -Skip 1)
& $exe @rest -m venv .venv
if ($LASTEXITCODE -ne 0) { exit 1 }
& .\.venv\Scripts\python.exe -m pip install -q --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { exit 1 }
Write-Host "Setup done. Next: double-click 'Open Photo Sorter.cmd'   (or: powershell -ExecutionPolicy Bypass -File .\start.ps1 -Demo)"
