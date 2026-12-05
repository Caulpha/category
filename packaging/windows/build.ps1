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
