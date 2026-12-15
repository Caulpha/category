"""File storage for per's data.json and diary files.

The on-disk layout is intentionally identical to the old per plugin so the
one-time migration and existing backups remain valid.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .migration import MigrationError, migrate_once, plugin_data_home
from .model import blank_data, normalize_data

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class StorageError(RuntimeError):
    """per's data or diary cannot be read or written."""


class Store:
    def __init__(self, home: str | Path | None = None) -> None:
        self.home = Path(home).expanduser() if home else plugin_data_home()
        self.data_path = self.home / "data.json"
        self.diary_dir = self.home / "diary"
        self.last_error = ""

    def initialize(self) -> dict[str, Any]:
        """Run the one-time import and return its report."""
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            return migrate_once(self.home)
        except MigrationError as exc:
            raise StorageError(str(exc)) from exc
        except OSError as exc:
            raise StorageError(f"无法访问 per 数据目录：{exc}") from exc

    def load(self) -> dict[str, Any]:
        if not self.data_path.is_file():
            return blank_data()
        try:
            raw = json.loads(self.data_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageError(f"无法读取 per 数据：{exc}") from exc
        try:
            return normalize_data(raw)
        except ValueError as exc:
            raise StorageError(str(exc)) from exc

    def save(self, data: dict[str, Any]) -> bool:
        """Atomically write data; return False and remember the error on failure."""
        try:
            self.data_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=f".{self.data_path.name}.", suffix=".tmp", dir=self.data_path.parent
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(data, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                os.replace(temporary, self.data_path)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            self.last_error = ""
            return True
        except OSError as exc:
            self.last_error = str(exc)
            return False

    def _diary_path(self, day: str) -> Path:
        if not _DATE_RE.match(day or ""):
            raise StorageError("日记日期格式不正确")
        return self.diary_dir / f"{day}.md"

    def read_diary(self, day: str) -> str:
        try:
            path = self._diary_path(day)
            return path.read_text(encoding="utf-8") if path.is_file() else ""
        except OSError as exc:
            raise StorageError(f"无法读取日记：{exc}") from exc

    def write_diary(self, day: str, text: str) -> None:
        try:
            path = self._diary_path(day)
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                os.replace(temporary, path)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            self.last_error = ""
        except OSError as exc:
            raise StorageError(f"无法写入日记：{exc}") from exc

    def diary_days(self) -> list[str]:
        if not self.diary_dir.is_dir():
            return []
        return sorted(path.stem for path in self.diary_dir.glob("*.md"))
