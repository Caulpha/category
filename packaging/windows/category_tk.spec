# -*- mode: python ; coding: utf-8 -*-
"""Build a one-folder Windows executable for the Tkinter frontend.

Run from the repository root:
    pyinstaller packaging/windows/category_tk.spec --noconfirm
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve().parents[1]
DATAS = [
    (str(ROOT / "migrations"), "migrations"),
    (str(ROOT / "category_app" / "vendor"), "category_app/vendor"),
    (str(ROOT / "packaging" / "category.svg"), "."),
]
PG_ROOT = ROOT / "pgsql"
if (PG_ROOT / "bin").is_dir():
    DATAS.append((str(PG_ROOT), "pgsql"))

a = Analysis(
    [str(ROOT / "packaging" / "windows" / "entry_tk.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=DATAS,
    hiddenimports=["psycopg_binary", "psycopg.rows", "markdown_it", "PIL", "PIL.ImageTk"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["category_app.app", "category_app.multae_view", "gi"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="category-tk",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    name="category-tk",
)
