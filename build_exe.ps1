<#
.SYNOPSIS
    Local Windows build script: pytest -> PyInstaller -> Inno Setup -> SHA256SUMS.txt
#>
param(
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoRoot

$Python = if (Test-Path ".\.venv\Scripts\python.exe") { ".\.venv\Scripts\python.exe" } else { "python" }
$PyInstaller = if (Test-Path ".\.venv\Scripts\pyinstaller.exe") { ".\.venv\Scripts\pyinstaller.exe" } else { "pyinstaller" }
$PyTest = if (Test-Path ".\.venv\Scripts\pytest.exe") { ".\.venv\Scripts\pytest.exe" } else { "pytest" }

# Read version from src/app/__init__.py
$InitContent = Get-Content ".\src\app\__init__.py" -Raw
if ($InitContent -notmatch '__version__\s*=\s*"([^"]+)"') {
    throw "Could not parse __version__ from src/app/__init__.py"
}
$Version = $Matches[1]
Write-Host "Building Office WhatsApp Sender v$Version" -ForegroundColor Cyan

if (-not $SkipTests) {
    Write-Host "==> Running pytest..." -ForegroundColor Yellow
    & $PyTest -v
    if ($LASTEXITCODE -ne 0) { throw "Tests failed. Aborting build." }
}

# Clean prior build artifacts
if (Test-Path ".\build") { Remove-Item -Recurse -Force ".\build" }
if (Test-Path ".\dist") { Remove-Item -Recurse -Force ".\dist" }

Write-Host "==> Building PyInstaller bundle..." -ForegroundColor Yellow
& $PyInstaller --clean --noconfirm ".\OfficeWhatsAppSender.spec"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }

# Locate Inno Setup 6 compiler (ISCC.exe)
$IsccCandidates = @(
    @(
        (Get-Command iscc -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source),
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path $_) }
)

if ($IsccCandidates.Count -eq 0) {
    throw "Inno Setup 6 (ISCC.exe) not found. Install Inno Setup 6 and re-run build_exe.ps1."
}
$Iscc = $IsccCandidates[0]

Write-Host "==> Compiling Inno Setup installer via $Iscc..." -ForegroundColor Yellow
& $Iscc "/DMyAppVersion=$Version" ".\installer\setup.iss"
if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed." }

$InstallerName = "OfficeWhatsAppSender-Setup-v$Version.exe"
$InstallerPath = Join-Path ".\dist" $InstallerName
if (-not (Test-Path $InstallerPath)) {
    throw "Expected installer not found at $InstallerPath"
}

$Hash = (Get-FileHash -Path $InstallerPath -Algorithm SHA256).Hash.ToLower()
$SumsPath = ".\dist\SHA256SUMS.txt"
"$Hash  $InstallerName" | Set-Content -Path $SumsPath -Encoding ascii

Write-Host ""
Write-Host "Build complete!" -ForegroundColor Green
Write-Host "  Installer : $InstallerPath"
Write-Host "  SHA-256   : $Hash"
Write-Host "  Checksums : $SumsPath"
