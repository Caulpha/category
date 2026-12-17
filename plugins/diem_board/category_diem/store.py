"""Storage for Diem's one-file-per-day multae diaries."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Final

from multae import MultaeReader, write_v1_document

_IMPORT_MARKER: Final = ".per-diary-imported"
_USE_DEFAULT_LEGACY: Final = object()


def _data_root() -> Path:
    configured = os.environ.get("XDG_DATA_HOME")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".local" / "share"


def default_home() -> Path:
    """Return Diem's own plugin data directory."""

    configured = os.environ.get("CATEGORY_DIEM_HOME")
    if configured:
        return Path(configured).expanduser()
    return _data_root() / "category" / "plugins" / "diem"


def default_legacy_dir() -> Path:
    """Return the location of diaries left behind by the per plugin."""

    configured = os.environ.get("CATEGORY_PER_HOME")
    if configured:
        return Path(configured).expanduser() / "diary"
    return _data_root() / "category" / "plugins" / "per" / "diary"


def legacy_dirs() -> tuple[Path, ...]:
    """Return every likely home of an old per diary directory.

    The per plugin's own data came first, then the standalone per homes that
    the old migration code used to copy from.  Paths that do not exist are
    skipped by the importer, so it is safe to include all of them.
    """

    candidates: list[Path] = []

    def add(path: Path) -> None:
        path = path.expanduser()
        if path not in candidates:
            candidates.append(path)

    add(default_legacy_dir())
    per_home = os.environ.get("PER_HOME")
    if per_home:
        add(Path(per_home) / "diary")
    explicit = os.environ.get("CATEGORY_PER_IMPORT")
    if explicit:
        path = Path(explicit).expanduser()
        # CATEGORY_PER_IMPORT accepts either a per data directory or its
        # data.json path; accept a diary directory next to either one.
        add(path / "diary")
        add(path.parent / "diary")
    add(_data_root() / "per" / "diary")
    return tuple(candidates)


def _day_from_name(name: str, suffix: str) -> date | None:
    if not name.endswith(suffix):
        return None
    stem = name[: -len(suffix)]
    if len(stem) != 10 or stem[4] != "-" or stem[7] != "-":
        return None
    if not (stem[:4].isdigit() and stem[5:7].isdigit() and stem[8:].isdigit()):
        return None
    try:
        day = date.fromisoformat(stem)
    except ValueError:
        return None
    return day if day.isoformat() == stem else None


class DiaryStore:
    """Own Diem's files and import old per diaries once.

    Files are valid multae containers named ``YYYY-MM-DD.multae``.  The store
    treats a text packet as empty when it contains only whitespace, and treats
    media packets with a non-zero payload as content.  A malformed file is not
    counted as a diary in the calendar or history, but it is never overwritten.
    """

    def __init__(
        self,
        home: str | os.PathLike[str] | None = None,
        *,
        legacy_dir: str | os.PathLike[str] | None | object = _USE_DEFAULT_LEGACY,
    ) -> None:
        self.home = Path(home).expanduser() if home is not None else default_home()
        if legacy_dir is _USE_DEFAULT_LEGACY:
            self.legacy_dirs = legacy_dirs()
        elif legacy_dir is None:
            self.legacy_dirs: tuple[Path, ...] = ()
        else:
            self.legacy_dirs = (Path(legacy_dir).expanduser(),)
        self._ready = False
        self.last_error = ""

    @property
    def import_marker(self) -> Path:
        return self.home / _IMPORT_MARKER

    def ensure_ready(self) -> None:
        """Create the data directory and perform the one-time legacy import."""

        if self._ready:
            return
        self.home.mkdir(parents=True, exist_ok=True)
        self._import_legacy()
        self._ready = True

    def path_for(self, day: date) -> Path:
        return self.home / f"{day.isoformat()}.multae"

    def ensure_day(self, day: date) -> Path:
        """Return the path for *day*, creating an empty diary if necessary."""

        self.ensure_ready()
        path = self.path_for(day)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            write_v1_document(path, "", [], text_format="text/markdown", allow_empty=True)
        return path

    def _files_by_day(self) -> dict[date, Path]:
        if not self.home.is_dir():
            return {}
        files: dict[date, Path] = {}
        for path in self.home.iterdir():
            if not path.is_file():
                continue
            day = _day_from_name(path.name, ".multae")
            if day is not None:
                files[day] = path
        return files

    def _is_nonempty(self, path: Path) -> bool:
        try:
            if path.stat().st_size == 0:
                return False
            reader = MultaeReader(path)
            try:
                for packet in reader.packets:
                    if reader.format_of(packet).startswith("text/"):
                        data = reader.read_packet(packet.packet_id)
                        if data.decode("utf-8", errors="replace").strip():
                            return True
                    elif packet.length:
                        return True
                return False
            finally:
                reader.close()
        except Exception:
            return False

    def is_day_nonempty(self, day: date) -> bool:
        path = self.path_for(day)
        return path.is_file() and self._is_nonempty(path)

    def nonempty_dates(self) -> set[date]:
        self.ensure_ready()
        return {day for day, path in self._files_by_day().items() if self._is_nonempty(path)}

    def history_dates(self, today: date) -> list[date]:
        """Return non-empty days before *today*, newest first."""

        return sorted((day for day in self.nonempty_dates() if day < today), reverse=True)

    def _import_legacy(self) -> None:
        marker = self.import_marker
        if marker.exists():
            return
        failed = False
        found_dir = False
        marker_parent = self.home
        for legacy in self.legacy_dirs:
            if not legacy.is_dir():
                continue
            found_dir = True
            try:
                sources = sorted(legacy.iterdir())
            except OSError as exc:
                failed = True
                self.last_error = f"读取旧日记目录 {legacy} 失败：{exc}"
                continue
            for source in sources:
                if not source.is_file():
                    continue
                day = _day_from_name(source.name, ".md")
                if day is None:
                    continue
                target = self.path_for(day)
                if target.exists():
                    continue
                try:
                    try:
                        text = source.read_text(encoding="utf-8")
                    except UnicodeDecodeError:
                        text = source.read_text(encoding="utf-8", errors="replace")
                    marker_parent.mkdir(parents=True, exist_ok=True)
                    write_v1_document(
                        target, text, [], text_format="text/markdown", allow_empty=True
                    )
                except Exception as exc:  # Import failures must not hide the source.
                    failed = True
                    self.last_error = f"旧日记 {source.name} 导入失败：{exc}"
        if failed or not found_dir:
            return
        try:
            marker_parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("imported from per diary\n", encoding="utf-8")
        except OSError as exc:
            self.last_error = f"写入导入标记失败：{exc}"


__all__ = [
    "DiaryStore",
    "default_home",
    "default_legacy_dir",
    "legacy_dirs",
]
