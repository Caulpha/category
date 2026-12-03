from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_typelib_dir = ROOT / "category_app" / "vendor" / "girepository-1.0"
if _typelib_dir.is_dir():
    _old_typelib_path = os.environ.get("GI_TYPELIB_PATH")
    os.environ["GI_TYPELIB_PATH"] = str(_typelib_dir) + (
        os.pathsep + _old_typelib_path if _old_typelib_path else ""
    )
