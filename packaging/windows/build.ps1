$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path "$PSScriptRoot\..\..")

py -3.12 -m venv .venv-build
. .\.venv-build\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install . pyinstaller
python packaging\windows\fetch_postgres.py
pyinstaller packaging\windows\category_tk.spec --noconfirm

$zip = Join-Path (Resolve-Path dist) "category-tk-windows.zip"
if (Test-Path $zip) { Remove-Item -Force $zip }
# Compress-Archive can leave a zero-byte archive for large trees; bsdtar is
# shipped with Windows 10+ and handles the bundled PostgreSQL directory.
tar.exe -a -c -f $zip -C dist category-tk
if (-not (Test-Path $zip) -or (Get-Item $zip).Length -eq 0) {
    throw "failed to create $zip"
}

Write-Host "Built dist\category-tk\category-tk.exe"
Write-Host "Smoke test: dist\category-tk\category-tk.exe --doctor"
Write-Host "Bundle: dist\category-tk-windows.zip"

# The Inno Setup compiler is not a build dependency of the Python package.
# Look in the usual per-machine/per-user locations and build the installer
# when it is available; keep the portable zip usable without it.
$iscc = @(
    "$env:ProgramFiles\Inno Setup 7\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    & $iscc "packaging\windows\category.iss"
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed with exit code $LASTEXITCODE" }
    Write-Host "Installer: dist\Category-Setup-0.1.0.exe"
} else {
    Write-Warning "ISCC.exe not found; skipped the installer (portable zip is still built)."
}
