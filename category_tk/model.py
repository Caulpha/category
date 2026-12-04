"""Pure helpers for the Tkinter frontend."""

from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path
from typing import Any


class PreviewError(Exception):
    """A file cannot be shown in the plain text editor."""


def decode_text(data: bytes) -> str:
    """Decode a managed file for editing.

    A NUL byte is treated as binary instead of silently replacing data.
    """
    if b"\x00" in data:
        raise PreviewError("这是二进制文件，暂不支持在文本编辑器中打开")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PreviewError(f"文件不是 UTF-8 文本：{exc}") from exc


def atomic_write_text(path: Path, text: str) -> None:
    """Write text atomically and keep the previous file mode when possible."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = None
    try:
        existing_mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        pass
    fd, temporary = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if existing_mode is not None:
            os.chmod(temporary, existing_mode)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def scan_dir(path: Path, *, managed_root: Path | None = None) -> list[dict[str, Any]]:
    """Read a directory without a database connection.

    Used by the offline mode and by tests.  Entries use the same shape as
    ``service.list_dir`` so the Tk tree can consume either source.
    """
    path = Path(path)
    managed = Path(managed_root).resolve() if managed_root else None
    try:
        entries = sorted(
            path.iterdir(),
            key=lambda item: (not item.is_dir(), item.name.casefold()),
        )
    except OSError as exc:
        raise PreviewError(f"无法读取目录：{exc}") from exc
    rows: list[dict[str, Any]] = []
    for item in entries:
        if item.is_symlink():
            continue
        if item.is_dir() and managed is not None and path.resolve() == managed and item.name == "default":
            continue
        try:
            size = None if item.is_dir() else item.stat().st_size
        except OSError:
            size = None
        rows.append(
            {
                "name": item.name,
                "path": str(item),
                "is_dir": item.is_dir(),
                "size": size,
                "registered": False,
                "file_id": None,
                "mime": None,
                "tag_count": 0,
            }
        )
    return rows


def root_paths(managed_root: Path, configured: list[str]) -> list[Path]:
    """Managed root first, then configured roots, without duplicates."""
    roots = [Path(managed_root).expanduser().resolve()]
    for item in configured:
        try:
            path = Path(item).expanduser().resolve()
        except (OSError, RuntimeError):
            continue
        if path not in roots:
            roots.append(path)
    return roots


def format_size(size: int | None) -> str:
    if size is None:
        return ""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return ""
