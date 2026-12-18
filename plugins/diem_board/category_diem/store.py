"""SQLite-backed canonical storage for Diem's daily multae diaries."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Final, Iterator

from multae import MultaeReader, write_v1_document

_IMPORT_MARKER: Final = ".per-diary-imported"
_USE_DEFAULT_LEGACY: Final = object()
DB_NAME: Final = "diem.sqlite3"
CACHE_DIR_NAME: Final = "cache"
_SCHEMA_VERSION: Final = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    date TEXT PRIMARY KEY,
    body BLOB NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    has_content INTEGER NOT NULL DEFAULT 0 CHECK (has_content IN (0, 1)),
    summary TEXT NOT NULL DEFAULT '',
    summary_state TEXT NOT NULL DEFAULT 'none'
        CHECK (summary_state IN ('none', 'pending', 'confirmed')),
    state TEXT NOT NULL DEFAULT 'open'
        CHECK (state IN ('open', 'sealed')),
    sealed_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_aliases (
    alias TEXT PRIMARY KEY COLLATE NOCASE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_vectors (
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL CHECK (dimensions > 0),
    vector BLOB NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tag_id, model)
);

CREATE TABLE IF NOT EXISTS entry_tags (
    entry_date TEXT NOT NULL REFERENCES entries(date) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'confirmed')),
    similarity REAL,
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (entry_date, tag_id)
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS entries_has_content ON entries(has_content);
CREATE INDEX IF NOT EXISTS entry_tags_by_tag ON entry_tags(tag_id);
"""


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


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _body_from_text(text: str) -> bytes:
    """Encode markdown as a complete, canonical multae container."""

    with tempfile.TemporaryDirectory(prefix="diem-") as raw:
        path = Path(raw) / "diary.multae"
        write_v1_document(path, text, [], text_format="text/markdown", allow_empty=True)
        return path.read_bytes()


def _content_from_path(path: Path) -> tuple[str, bool]:
    """Return derived searchable text and whether the document has content."""

    reader = MultaeReader(path)
    try:
        parts: list[str] = []
        has_media = False
        for packet in reader.packets:
            if reader.format_of(packet).startswith("text/"):
                data = reader.read_packet(packet.packet_id)
                parts.append(data.decode("utf-8", errors="replace"))
            elif packet.length:
                has_media = True
        text = "\n".join(parts).strip()
        return text, bool(text) or has_media
    finally:
        reader.close()


class DiarySealedError(RuntimeError):
    """Raised when a write targets a diary that has been sealed."""


class DiaryStore:
    """Own Diem's canonical SQLite database, cache, and legacy imports.

    The SQLite database is the single source of truth.  The multae editor is
    handed a disposable cache file under ``cache/``; after it saves, the file
    content is copied back into the database.  Assignments to a sealed entry
    are rejected.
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
        self.db_path = self.home / DB_NAME
        self.cache_dir = self.home / CACHE_DIR_NAME
        self._ready = False
        self.last_error = ""

    @property
    def import_marker(self) -> Path:
        return self.home / _IMPORT_MARKER

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _meta_value(connection: sqlite3.Connection, key: str) -> str | None:
        row = connection.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else str(row["value"])

    @staticmethod
    def _set_meta(connection: sqlite3.Connection, key: str, value: str) -> None:
        connection.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version > _SCHEMA_VERSION:
            raise sqlite3.DatabaseError(
                f"diem database schema {version} is newer than supported {_SCHEMA_VERSION}"
            )
        connection.executescript(_SCHEMA)
        connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def ensure_ready(self) -> None:
        """Create the database and import old diaries if this is a new store."""

        if self._ready:
            return
        self.last_error = ""
        self.home.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            self._ensure_schema(connection)
        with self._connect() as connection:
            if self._meta_value(connection, "files_imported") is None:
                self._import_multae_files(connection)
                self._set_meta(connection, "files_imported", "1")
        self._import_legacy()
        self._ready = True

    def _insert_entry(
        self,
        connection: sqlite3.Connection,
        day: date,
        body: bytes,
        text: str,
        has_content: bool,
        now: str,
    ) -> None:
        connection.execute(
            "INSERT OR IGNORE INTO entries"
            " (date, body, text, has_content, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (day.isoformat(), body, text, 1 if has_content else 0, now, now),
        )

    def _import_multae_files(self, connection: sqlite3.Connection) -> None:
        try:
            sources = sorted(self.home.iterdir())
        except OSError as exc:
            self.last_error = f"读取旧日记目录 {self.home} 失败：{exc}"
            return
        now = _now()
        for source in sources:
            if not source.is_file():
                continue
            day = _day_from_name(source.name, ".multae")
            if day is None:
                continue
            try:
                text, has_content = _content_from_path(source)
                body = source.read_bytes()
            except Exception as exc:
                self.last_error = f"旧日记 {source.name} 导入失败：{exc}"
                continue
            self._insert_entry(connection, day, body, text, has_content, now)

    def _import_legacy(self) -> None:
        marker = self.import_marker
        if marker.exists():
            return
        failed = False
        found_dir = False
        now = _now()
        with self._connect() as connection:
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
                    try:
                        try:
                            text = source.read_text(encoding="utf-8")
                        except UnicodeDecodeError:
                            text = source.read_text(encoding="utf-8", errors="replace")
                        body = _body_from_text(text)
                        self._insert_entry(
                            connection,
                            day,
                            body,
                            text.strip(),
                            bool(text.strip()),
                            now,
                        )
                    except Exception as exc:  # Import failures must not hide the source.
                        failed = True
                        self.last_error = f"旧日记 {source.name} 导入失败：{exc}"
            if failed or not found_dir:
                return
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text("imported from per diary\n", encoding="utf-8")
            except OSError as exc:
                self.last_error = f"写入导入标记失败：{exc}"

    def cache_path(self, day: date) -> Path:
        return self.cache_dir / f"{day.isoformat()}.multae"

    def _write_cache(self, day: date, body: bytes) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        target = self.cache_path(day)
        fd, temporary = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=self.cache_dir
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(body)
            os.replace(temporary, target)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        return target

    def ensure_day(self, day: date) -> Path:
        """Materialize *day* for editing, creating an empty database row if needed."""

        self.ensure_ready()
        body: bytes
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state, body FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
            if row is None:
                body = _body_from_text("")
                connection.execute(
                    "INSERT INTO entries"
                    " (date, body, text, has_content, created_at, updated_at)"
                    " VALUES (?, ?, '', 0, ?, ?)",
                    (day.isoformat(), body, _now(), _now()),
                )
            else:
                if row["state"] == "sealed":
                    raise DiarySealedError(f"{day.isoformat()} 已封存，不能修改")
                body = bytes(row["body"])
        return self._write_cache(day, body)

    def materialize(self, day: date) -> Path | None:
        """Write a disposable copy of *day*'s current body for reading."""

        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT body FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
        if row is None:
            return None
        return self._write_cache(day, bytes(row["body"]))

    def sync_from_cache(self, day: date) -> None:
        """Copy the editor cache file back into the database."""

        self.ensure_ready()
        path = self.cache_path(day)
        if not path.is_file():
            raise FileNotFoundError(f"日记缓存文件不存在：{path}")
        body = path.read_bytes()
        text, has_content = _content_from_path(path)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE entries"
                " SET body = ?, text = ?, has_content = ?, updated_at = ?"
                " WHERE date = ? AND state = 'open'",
                (body, text, 1 if has_content else 0, _now(), day.isoformat()),
            )
            if cursor.rowcount:
                return
            row = connection.execute(
                "SELECT state FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
        if row is None:
            raise KeyError(day)
        raise DiarySealedError(f"{day.isoformat()} 已封存，不能修改")

    def body_for(self, day: date) -> bytes | None:
        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT body FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
        return None if row is None else bytes(row["body"])

    def text_for(self, day: date) -> str | None:
        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT text FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
        return None if row is None else str(row["text"])

    def state_for(self, day: date) -> str | None:
        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
        return None if row is None else str(row["state"])

    def is_sealed(self, day: date) -> bool:
        return self.state_for(day) == "sealed"

    def is_day_nonempty(self, day: date) -> bool:
        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT has_content FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
        return bool(row and row["has_content"])

    def nonempty_dates(self) -> set[date]:
        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT date FROM entries WHERE has_content = 1"
            ).fetchall()
        return {date.fromisoformat(str(row["date"])) for row in rows}

    def history_dates(self, today: date) -> list[date]:
        """Return non-empty days before *today*, newest first."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT date FROM entries"
                " WHERE has_content = 1 AND date < ?"
                " ORDER BY date DESC",
                (today.isoformat(),),
            ).fetchall()
        return [date.fromisoformat(str(row["date"])) for row in rows]

    def summary_for(self, day: date) -> tuple[str, str] | None:
        """Return ``(summary, summary_state)`` for *day*, if it exists."""

        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT summary, summary_state FROM entries WHERE date = ?",
                (day.isoformat(),),
            ).fetchone()
        return None if row is None else (str(row["summary"]), str(row["summary_state"]))

    def pending_entries(self) -> list[dict[str, object]]:
        """Return entries that still have pending tags or a pending summary."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT date, text, summary, summary_state FROM entries"
                " WHERE summary_state = 'pending'"
                " OR EXISTS (SELECT 1 FROM entry_tags"
                "            WHERE entry_tags.entry_date = entries.date"
                "              AND entry_tags.state = 'pending')"
                " ORDER BY date DESC"
            ).fetchall()
            result: list[dict[str, object]] = []
            for row in rows:
                tag_rows = connection.execute(
                    "SELECT tags.id AS tag_id, tags.name,"
                    " entry_tags.similarity, entry_tags.source"
                    " FROM entry_tags"
                    " JOIN tags ON tags.id = entry_tags.tag_id"
                    " WHERE entry_tags.entry_date = ? AND entry_tags.state = 'pending'"
                    " ORDER BY entry_tags.similarity IS NULL,"
                    " entry_tags.similarity DESC, tags.name COLLATE NOCASE",
                    (row["date"],),
                ).fetchall()
                result.append(
                    {
                        "day": date.fromisoformat(str(row["date"])),
                        "text": str(row["text"]),
                        "summary": str(row["summary"]),
                        "summary_state": str(row["summary_state"]),
                        "tags": [
                            {
                                "tag_id": int(tag["tag_id"]),
                                "name": str(tag["name"]),
                                "similarity": tag["similarity"],
                                "source": str(tag["source"]),
                            }
                            for tag in tag_rows
                        ],
                    }
                )
        return result

    def pending_count(self) -> int:
        """Count the pending tag and summary decisions waiting for the user."""

        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT (SELECT COUNT(*) FROM entry_tags WHERE state = 'pending')"
                " + (SELECT COUNT(*) FROM entries WHERE summary_state = 'pending')"
                " AS n"
            ).fetchone()
        return int(row["n"])

    def seal_due(self, today: date) -> int:
        """Seal entries older than yesterday and return the number sealed."""

        self.ensure_ready()
        cutoff = (today - timedelta(days=1)).isoformat()
        now = _now()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE entries"
                " SET state = 'sealed', sealed_at = COALESCE(sealed_at, ?), updated_at = ?"
                " WHERE state = 'open' AND date < ?",
                (now, now, cutoff),
            )
            return cursor.rowcount

    def seal(self, day: date) -> bool:
        """Seal *day* manually without deleting its content."""

        self.ensure_ready()
        now = _now()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE entries"
                " SET state = 'sealed', sealed_at = COALESCE(sealed_at, ?), updated_at = ?"
                " WHERE date = ? AND state = 'open'",
                (now, now, day.isoformat()),
            )
            if cursor.rowcount:
                return True
            row = connection.execute(
                "SELECT state FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
        if row is None:
            raise KeyError(day)
        return False


__all__ = [
    "DB_NAME",
    "DiarySealedError",
    "DiaryStore",
    "default_home",
    "default_legacy_dir",
    "legacy_dirs",
]
