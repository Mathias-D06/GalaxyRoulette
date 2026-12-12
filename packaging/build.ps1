# Builds dist\GalaxyRoulette.exe (one file, no console) and runs its self-test.
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# First run sets up .venv (needs Python 3.12 from python.org or `winget install Python.Python.3.12`).
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    "Creating .venv with Python 3.12..."
    & py -3.12 -m venv (Join-Path $root ".venv")
    if ($LASTEXITCODE -ne 0) { throw "couldn't create .venv: is Python 3.12 installed? (py -3.12)" }
    & $py -m pip install --upgrade pip
}
& $py -m pip install -r (Join-Path $root "requirements-dev.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

& $py -m PyInstaller --noconfirm --clean `
    --distpath (Join-Path $root "dist") `
    --workpath (Join-Path $root "build") `
    (Join-Path $root "packaging\GalaxyRoulette.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$exe = Join-Path $root "dist\GalaxyRoulette.exe"
$p = Start-Process $exe -ArgumentList "--selftest" -Wait -PassThru
Get-Content (Join-Path $env:LOCALAPPDATA "GalaxyRoulette\selftest.txt")
if ($p.ExitCode -ne 0) { throw "self-test failed (exit $($p.ExitCode))" }
"{0:N1} MB  {1}" -f ((Get-Item $exe).Length / 1MB), $exe
