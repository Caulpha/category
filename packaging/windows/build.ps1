$ErrorActionPreference = "Stop"
Set-Location (Resolve-Path "$PSScriptRoot\..\..")

py -3.12 -m venv .venv-build
. .\.venv-build\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install . pyinstaller
pyinstaller packaging\windows\category_tk.spec --noconfirm

Write-Host "Built dist\category-tk\category-tk.exe"
Write-Host "Smoke test: dist\category-tk\category-tk.exe --doctor"
