"""Shared UTF-8 text-file helpers for browser and desktop editing.

This module deliberately has no GTK, database, or history dependency: it only
decides which library files are text-editable, reads them with a raw-byte
revision hash, and replaces their contents atomically.  Callers own access
checks and snapshots.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import tempfile
from pathlib import Path
from typing import Any

from .special_tokens import CATEGORY_REF_RE

MAX_TEXT_BYTES = 8 * 1024 * 1024
TEXT_MIMES = {
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-yaml",
}
TEXT_SUFFIXES = {".md", ".markdown", ".mdown", ".txt", ".text", ".json", ".yaml", ".yml"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".svg"}


class TextEditError(Exception):
    """A user-facing text editing failure."""


class NotEditableError(TextEditError):
    """The file's type is not supported by the text editor."""


class TextValidationError(TextEditError):
    """An edit request payload is malformed."""


class TextFileTooLargeError(TextEditError):
    """The file exceeds the editable text size limit."""


class TextEncodingError(TextEditError):
    """The file cannot be decoded as UTF-8."""


class TextConflictError(TextEditError):
    """The file changed since the editor loaded its base revision."""


class TextReadError(TextEditError):
    """The file could not be read from disk."""


class TextWriteError(TextEditError):
    """The file could not be replaced atomically on disk."""


class SelfReferenceError(TextEditError):
    """The new content links to the file being saved."""

    def __init__(self, file_ids: list[int]) -> None:
        self.file_ids = tuple(file_ids)
        refs = "、".join(f"{{{{category:{file_id}}}}}" for file_id in file_ids)
        super().__init__(f"不能引用当前文件自身：{refs}")


def normalize_newlines(text: str) -> str:
    """Match the desktop editor's universal-newline view of text files."""

    return text.replace("\r\n", "\n").replace("\r", "\n")


def is_editable_text(row: dict[str, Any]) -> bool:
    """Return whether a service file row should offer in-browser editing."""

    rel_path = str(row.get("rel_path") or "")
    suffix = Path(rel_path).suffix.lower()
    mime = str(row.get("mime") or "").strip().lower()
    if not mime:
        mime = mimetypes.guess_type(rel_path)[0] or "application/octet-stream"
    if suffix == ".multae":
        return False
    if mime == "application/pdf" or suffix == ".pdf":
        return False
    if mime.startswith("image/") or suffix in _IMAGE_SUFFIXES:
        return False
    return mime.startswith("text/") or mime in TEXT_MIMES or suffix in TEXT_SUFFIXES


def self_reference_ids(text: str, file_id: int) -> list[int]:
    ids: list[int] = []
    for match in CATEGORY_REF_RE.finditer(text):
        referenced = int(match.group(1))
        if referenced == file_id and referenced not in ids:
            ids.append(referenced)
    return ids


def read_text(path: Path) -> tuple[str, str, int]:
    """Return ``(text, sha256_of_raw_bytes, raw_size)`` for editing.

    The revision hash covers the exact on-disk bytes, while the returned text
    uses universal newlines just like the desktop editor.  A later save of
    changed content therefore rewrites line endings only when the user saves.
    """

    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise TextReadError(f"读取文件失败：{exc}") from exc
    if len(data) > MAX_TEXT_BYTES:
        raise TextFileTooLargeError("文件超过 8 MB，暂不支持在线编辑")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TextEncodingError("文件不是 UTF-8 文本，无法在线编辑") from exc
    return normalize_newlines(text), hashlib.sha256(data).hexdigest(), len(data)


def write_text(path: Path, text: str) -> tuple[str, int]:
    """Atomically replace ``path`` and return ``(sha256, size)``."""

    data = normalize_newlines(text).encode("utf-8")
    if len(data) > MAX_TEXT_BYTES:
        raise TextFileTooLargeError("文件超过 8 MB，暂不支持在线保存")
    fd, tmp_name = -1, ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = 0o644
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            pass
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.tmp-",
        )
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
        tmp_name = ""
    except OSError as exc:
        raise TextWriteError(f"保存文件失败：{exc}") from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name:
            try:
                Path(tmp_name).unlink(missing_ok=True)
            except OSError:
                pass
    return hashlib.sha256(data).hexdigest(), len(data)
