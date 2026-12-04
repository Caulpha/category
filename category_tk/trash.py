"""Move files to the platform trash without permanently deleting them.

The Tk frontend must never silently destroy a user file.  Windows uses the
shell's Recycle Bin; freedesktop systems use the standard Trash layout.  The
module stays UI-free so both the app and tests can exercise it.
"""

from __future__ import annotations

import ctypes
import os
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import quote


class TrashError(OSError):
    """The file could not be moved to the platform trash."""


def _windows_trash(path: Path) -> None:
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    source = ctypes.create_unicode_buffer(str(path.resolve()) + "\0\0")
    operation = SHFILEOPSTRUCTW()
    operation.wFunc = 3  # FO_DELETE
    operation.pFrom = ctypes.cast(source, wintypes.LPCWSTR)
    operation.fFlags = 0x40 | 0x10 | 0x4 | 0x400  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    shell32.SHFileOperationW.restype = ctypes.c_int
    result = shell32.SHFileOperationW(ctypes.byref(operation))
    if result != 0 or operation.fAnyOperationsAborted:
        code = ctypes.get_last_error() or result
        raise TrashError(f"无法移入回收站（错误 {code}）")


def _trash_root() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(data_home) if data_home else Path.home() / ".local" / "share"
    return base / "Trash"


def _unique_target(directory: Path, name: str) -> Path:
    target = directory / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    for index in range(2, 10000):
        candidate = directory / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    raise TrashError("回收站中同名文件过多")


def _freedesktop_trash(path: Path) -> Path:
    root = _trash_root()
    files = root / "files"
    info = root / "info"
    try:
        files.mkdir(parents=True, exist_ok=True)
        info.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise TrashError(f"无法创建回收站目录：{exc}") from exc
    target = _unique_target(files, path.name)
    try:
        shutil.move(str(path), str(target))
    except OSError as exc:
        raise TrashError(f"无法移入回收站：{exc}") from exc
    info_file = info / f"{target.name}.trashinfo"
    content = (
        "[Trash Info]\n"
        f"Path={quote(str(path.resolve()))}\n"
        f"DeletionDate={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n"
    )
    try:
        info_file.write_text(content, encoding="utf-8")
    except OSError as exc:
        try:
            shutil.move(str(target), str(path))
        except OSError:
            pass
        raise TrashError(f"无法写入回收站元数据：{exc}") from exc
    return target


def move_to_trash(path: Path) -> Path | None:
    """Move *path* to the platform trash.

    Returns the new path on freedesktop systems; Windows does not expose the
    Recycle Bin path, so it returns None.  Raises ``FileNotFoundError`` if the
    file vanished and ``TrashError`` if the move failed.
    """
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(source)
    if os.name == "nt":
        _windows_trash(source)
        if source.exists():
            raise TrashError("文件仍在原位置")
        return None
    return _freedesktop_trash(source)
