#!/usr/bin/env python3
"""Compatibility entry point for :mod:`category_app.pdf_to_multae`."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from category_app.pdf_to_multae import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
