# Builds dist\GalaxyRoulette\, runs its self-test, and compiles the Windows installer
# dist\GalaxyRoulette-Setup-<version>.exe using Inno Setup 6.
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

$version = (& $py -c "import galaxy_roulette; print(galaxy_roulette.__version__)").Trim()
if (-not $version) { throw "couldn't read galaxy_roulette.__version__" }

& $py -m PyInstaller --noconfirm --clean `
    --distpath (Join-Path $root "dist") `
    --workpath (Join-Path $root "build") `
    (Join-Path $root "packaging\GalaxyRoulette.spec")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$exe = Join-Path $root "dist\GalaxyRoulette\GalaxyRoulette.exe"
$p = Start-Process $exe -ArgumentList "--selftest" -Wait -PassThru
Get-Content (Join-Path $env:LOCALAPPDATA "GalaxyRoulette\selftest.txt")
if ($p.ExitCode -ne 0) { throw "self-test failed (exit $($p.ExitCode))" }

$isccCandidates = @(
    (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe")
) | Where-Object { $_ -and (Test-Path $_) }

$iscc = $isccCandidates | Select-Object -First 1
if (-not $iscc) {
    throw "Inno Setup 6 (ISCC.exe) not found. Install it with: winget install JRSoftware.InnoSetup"
}

& $iscc "/DAppVersion=$version" (Join-Path $root "packaging\GalaxyRoulette.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup build failed" }

$installer = Join-Path $root "dist\GalaxyRoulette-Setup-$version.exe"
"{0:N1} MB  {1}" -f ((Get-Item $installer).Length / 1MB), $installer
