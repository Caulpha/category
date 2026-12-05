"""Locations that differ between a source checkout and an installed app."""

from __future__ import annotations

import os
import shutil
import sys
import sysconfig
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
SOURCE_ROOT = PACKAGE_DIR.parent
WINDOWS = os.name == "nt"


def is_source_tree() -> bool:
    """True when running from the repository checkout."""
    return (SOURCE_ROOT / "pyproject.toml").is_file() and (
        SOURCE_ROOT / "category_app"
    ).is_dir()


def _windows_dir(variable: str, fallback: str) -> Path:
    value = os.environ.get(variable)
    root = Path(value).expanduser() if value else Path.home() / fallback
    return root / "category"


def platform_data_home() -> Path:
    """Platform data directory, independent of the source checkout.

    History, semantic models and vectors live here even when the managed files
    still use the historical repository ``file/`` root.
    """
    if WINDOWS:
        return _windows_dir("LOCALAPPDATA", "AppData/Local")
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "category"


def config_dir() -> Path:
    """Roaming configuration directory (Windows uses %APPDATA%)."""
    if WINDOWS:
        return _windows_dir("APPDATA", "AppData/Roaming")
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "category"


def cache_home() -> Path:
    """Disposable cache directory (Windows uses %LOCALAPPDATA%)."""
    if WINDOWS:
        return _windows_dir("LOCALAPPDATA", "AppData/Local")
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".cache"
    return root / "category"


def state_home() -> Path:
    """Persistent logs and runtime state."""
    if WINDOWS:
        return _windows_dir("LOCALAPPDATA", "AppData/Local")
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


def find_postgres_bin() -> str | None:
    """Locate a PostgreSQL bin directory bundled with the app.

    The Windows one-folder build ships ``pgsql/bin``; a pip install may place
    it under the package vendor directory.  Tests and advanced users can set
    ``CATEGORY_PG_BIN`` to an explicit directory.
    """
    override = os.environ.get("CATEGORY_PG_BIN")
    candidates: list[Path] = []
    if override and override.strip():
        candidates.append(Path(override.strip()).expanduser())
    bundle = getattr(sys, "_MEIPASS", "")
    if bundle:
        candidates.append(Path(bundle) / "pgsql" / "bin")
    candidates.extend(
        [
            Path(sys.executable).resolve().parent / "pgsql" / "bin",
            Path(sys.executable).resolve().parent / "_internal" / "pgsql" / "bin",
            SOURCE_ROOT / "pgsql" / "bin",
            SOURCE_ROOT / "packaging" / "windows" / "pgsql" / "bin",
            PACKAGE_DIR / "vendor" / "pgsql" / "bin",
        ]
    )
    suffix = ".exe" if WINDOWS else ""
    for candidate in candidates:
        if (candidate / f"pg_ctl{suffix}").is_file() and (
            candidate / f"postgres{suffix}"
        ).is_file():
            return str(candidate.resolve())
    return None


def find_pg_dump() -> str | None:
    """Locate pg_dump, including EDB installs outside PATH on Windows."""
    override = os.environ.get("CATEGORY_PG_DUMP")
    if override and Path(override).is_file():
        return override
    bundled = find_postgres_bin()
    if bundled:
        candidate = Path(bundled) / ("pg_dump.exe" if WINDOWS else "pg_dump")
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("pg_dump")
    if found:
        return found
    if WINDOWS:
        roots = [
            os.environ.get("ProgramFiles"),
            os.environ.get("ProgramFiles(x86)"),
        ]
        for root in roots:
            if not root:
                continue
            for candidate in sorted(
                Path(root).glob("PostgreSQL/*/bin/pg_dump.exe"), reverse=True
            ):
                return str(candidate)
    return None


def find_pg_restore() -> str | None:
    """Locate pg_restore next to pg_dump or in a standard PostgreSQL install."""
    override = os.environ.get("CATEGORY_PG_RESTORE")
    if override and Path(override).is_file():
        return override
    dump = os.environ.get("CATEGORY_PG_DUMP")
    if dump:
        sibling = Path(dump).with_name("pg_restore.exe" if WINDOWS else "pg_restore")
        if sibling.is_file():
            return str(sibling)
    bundled = find_postgres_bin()
    if bundled:
        candidate = Path(bundled) / ("pg_restore.exe" if WINDOWS else "pg_restore")
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("pg_restore")
    if found:
        return found
    dump_found = find_pg_dump()
    if dump_found:
        sibling = Path(dump_found).with_name("pg_restore.exe" if WINDOWS else "pg_restore")
        if sibling.is_file():
            return str(sibling)
    if WINDOWS:
        for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")):
            if not root:
                continue
            for candidate in sorted(
                Path(root).glob("PostgreSQL/*/bin/pg_restore.exe"), reverse=True
            ):
                return str(candidate)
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


def postgres_data_dir() -> Path:
    """Directory for the optional app-managed PostgreSQL cluster."""
    override = os.environ.get("CATEGORY_PG_DATA")
    if override and override.strip():
        return Path(override.strip()).expanduser()
    return platform_data_home() / "pgsql"


def postgres_connection_path() -> Path:
    """Connection metadata for the app-managed cluster (password/port)."""
    data = postgres_data_dir()
    return data.with_name(data.name + "-connection.json")


def postgres_log_path() -> Path:
    """Log next to the cluster so two clusters never fight over one file."""
    data = postgres_data_dir()
    return data.with_name(data.name + ".log")
