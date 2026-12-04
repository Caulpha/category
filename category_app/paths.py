"""Locations that differ between a source checkout and an installed app."""

from __future__ import annotations

import os
import sys
import sysconfig
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
SOURCE_ROOT = PACKAGE_DIR.parent


def is_source_tree() -> bool:
    """True when running from the repository checkout."""
    return (SOURCE_ROOT / "pyproject.toml").is_file() and (
        SOURCE_ROOT / "category_app"
    ).is_dir()


def data_home() -> Path:
    """Mutable application data.

    A source checkout keeps the historical ``<repo>/file`` root.  An installed
    package must never write into site-packages, so it uses XDG data.
    """
    override = os.environ.get("CATEGORY_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if is_source_tree():
        return SOURCE_ROOT
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "category"


def migrations_dir() -> Path:
    """Find migrations in a checkout or in a pip-installed data directory."""
    override = os.environ.get("CATEGORY_MIGRATIONS_DIR")
    if override:
        return Path(override).expanduser()
    local = SOURCE_ROOT / "migrations"
    if local.is_dir():
        return local
    candidates = [
        Path(sysconfig.get_path("data")) / "share" / "category" / "migrations",
        Path(sys.prefix) / "share" / "category" / "migrations",
        Path(sys.base_prefix) / "share" / "category" / "migrations",
        Path.home() / ".local" / "share" / "category" / "migrations",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return local
