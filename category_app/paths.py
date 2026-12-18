"""Locations that differ between a source checkout and an installed app."""

from __future__ import annotations

import os
import shutil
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


def platform_data_home() -> Path:
    """XDG data directory, independent of the source checkout.

    History, semantic models and vectors live here even when the managed files
    still use the historical repository ``file/`` root.
    """
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "category"


def plugin_data_root() -> Path:
    """Directory holding plugins' private application data."""
    return platform_data_home() / "plugins"


def config_dir() -> Path:
    """XDG configuration directory."""
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "category"


def cache_home() -> Path:
    """Disposable XDG cache directory."""
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".cache"
    return root / "category"


def state_home() -> Path:
    """Persistent XDG logs and runtime state."""
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "category"


def data_home() -> Path:
    """Mutable managed files.

    A source checkout keeps the historical ``<repo>/file`` root.  An installed
    package must never write into site-packages, so it uses platform data.
    """
    override = os.environ.get("CATEGORY_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if is_source_tree():
        return SOURCE_ROOT
    return platform_data_home()


def find_pg_dump() -> str | None:
    """Locate pg_dump from an explicit override or the current PATH."""
    override = os.environ.get("CATEGORY_PG_DUMP")
    if override and Path(override).is_file():
        return override
    return shutil.which("pg_dump")


def find_pg_restore() -> str | None:
    """Locate pg_restore next to pg_dump or on the current PATH."""
    override = os.environ.get("CATEGORY_PG_RESTORE")
    if override and Path(override).is_file():
        return override
    dump = os.environ.get("CATEGORY_PG_DUMP")
    if dump:
        sibling = Path(dump).with_name("pg_restore")
        if sibling.is_file():
            return str(sibling)
    found = shutil.which("pg_restore")
    if found:
        return found
    dump_found = find_pg_dump()
    if dump_found:
        sibling = Path(dump_found).with_name("pg_restore")
        if sibling.is_file():
            return str(sibling)
    return None


def migrations_dir() -> Path:
    """Find migrations in a checkout or in a pip-installed data directory."""
    override = os.environ.get("CATEGORY_MIGRATIONS_DIR")
    if override:
        return Path(override).expanduser()
    local = SOURCE_ROOT / "migrations"
    if local.is_dir():
        return local
    candidates: list[Path] = []
    bundle = getattr(sys, "_MEIPASS", "")
    if bundle:
        candidates.append(Path(bundle) / "migrations")
    candidates.extend([
        Path(sysconfig.get_path("data")) / "share" / "category" / "migrations",
        Path(sys.prefix) / "share" / "category" / "migrations",
        Path(sys.base_prefix) / "share" / "category" / "migrations",
        platform_data_home() / "migrations",
    ])
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return local
