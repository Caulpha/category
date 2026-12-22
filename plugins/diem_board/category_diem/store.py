"""SQLite-backed canonical storage for Diem's daily multae diaries."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final, Iterable, Iterator, Mapping

from multae import MultaeReader, write_v1_document

from .model import (
    DiaryInvariantError,
    DiaryValidationError,
    normalize_clock_time,
    normalize_state,
    normalize_summary_kind,
    normalize_tag_category,
)

_IMPORT_MARKER: Final = ".per-diary-imported"
_USE_DEFAULT_LEGACY: Final = object()
DB_NAME: Final = "diem.sqlite3"
CACHE_DIR_NAME: Final = "cache"
TAG_SUMMARY_THRESHOLD: Final = 10
_SCHEMA_VERSION: Final = 3

# Kept for tests and for reading databases created by the first schema.
_SCHEMA_V1 = """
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
    category TEXT NOT NULL DEFAULT 'theme'
        CHECK (category IN ('event', 'thought', 'feeling', 'interpersonal', 'theme')),
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'confirmed')),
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

CREATE TABLE IF NOT EXISTS tag_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL
        CHECK (category IN ('event', 'thought', 'feeling', 'interpersonal', 'theme')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_group_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    joined_at TEXT NOT NULL,
    left_at TEXT
);

CREATE TABLE IF NOT EXISTS tag_group_merges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    target_group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    source_name TEXT NOT NULL,
    target_name TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_group_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL CHECK (event_type IN ('rename', 'category')),
    old_name TEXT NOT NULL DEFAULT '',
    new_name TEXT NOT NULL DEFAULT '',
    old_category TEXT NOT NULL DEFAULT '',
    new_category TEXT NOT NULL DEFAULT '',
    old_tag_id INTEGER,
    new_tag_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_merge_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    target_group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    source_name TEXT NOT NULL,
    target_name TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'accepted', 'dismissed')),
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS summary_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_date TEXT NOT NULL REFERENCES entries(date) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'event'
        CHECK (kind IN ('event', 'thought', 'feeling')),
    body TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'confirmed')),
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS summary_tags (
    summary_id INTEGER NOT NULL REFERENCES summary_items(id) ON DELETE CASCADE,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    state TEXT NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'confirmed')),
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (summary_id, tag_id)
);

CREATE TABLE IF NOT EXISTS tag_summary_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    source_count INTEGER NOT NULL DEFAULT 0 CHECK (source_count >= 0),
    last_checked_count INTEGER NOT NULL DEFAULT 0 CHECK (last_checked_count >= 0),
    source TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_summary_sources (
    version_id INTEGER NOT NULL REFERENCES tag_summary_versions(id) ON DELETE CASCADE,
    summary_id INTEGER NOT NULL,
    summary_updated_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (version_id, summary_id)
);

CREATE TABLE IF NOT EXISTS tag_summary_checks (
    group_id INTEGER PRIMARY KEY REFERENCES tag_groups(id) ON DELETE CASCADE,
    checked_count INTEGER NOT NULL DEFAULT 0 CHECK (checked_count >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entry_date TEXT NOT NULL,
    title TEXT NOT NULL,
    start_time TEXT NOT NULL DEFAULT '',
    end_time TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS entries_has_content ON entries(has_content);
CREATE INDEX IF NOT EXISTS calendar_events_by_date
    ON calendar_events(entry_date, start_time);
CREATE INDEX IF NOT EXISTS summary_items_by_entry ON summary_items(entry_date);
CREATE INDEX IF NOT EXISTS summary_tags_by_tag ON summary_tags(tag_id);
CREATE INDEX IF NOT EXISTS tag_group_members_by_group ON tag_group_members(group_id);
CREATE INDEX IF NOT EXISTS tag_groups_by_name ON tag_groups(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS tag_summary_versions_by_group ON tag_summary_versions(group_id);
CREATE INDEX IF NOT EXISTS tag_group_merges_by_target ON tag_group_merges(target_group_id);
CREATE INDEX IF NOT EXISTS tag_group_events_by_group ON tag_group_events(group_id);
CREATE INDEX IF NOT EXISTS tag_merge_suggestions_by_state
    ON tag_merge_suggestions(state, source_group_id);
CREATE UNIQUE INDEX IF NOT EXISTS tag_group_members_active
    ON tag_group_members(tag_id) WHERE left_at IS NULL;
"""

_SCHEMA_STATEMENTS: Final = tuple(
    statement.strip() for statement in _SCHEMA.split(";") if statement.strip()
)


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
    return datetime.now(timezone.utc).isoformat()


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
            "INSERT INTO meta(key, value) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    @staticmethod
    def _table_names(connection: sqlite3.Connection) -> set[str]:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

    @staticmethod
    def _column_names(connection: sqlite3.Connection, table: str) -> set[str]:
        return {
            str(row[1]) for row in connection.execute(f"PRAGMA table_info({table})")
        }

    @staticmethod
    def _group_for_name(connection: sqlite3.Connection, name: str) -> int | None:
        row = connection.execute(
            "SELECT m.group_id FROM tags t"
            " JOIN tag_group_members m ON m.tag_id = t.id AND m.left_at IS NULL"
            " WHERE t.name = ? COLLATE NOCASE"
            " LIMIT 1",
            (name,),
        ).fetchone()
        return None if row is None else int(row["group_id"])

    @staticmethod
    def _group_row(
        connection: sqlite3.Connection, group_id: int
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT g.id, g.name, g.category, g.created_at, g.updated_at,"
            " pt.id AS primary_tag_id, pt.state AS state"
            " FROM tag_groups g"
            " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
            " JOIN tag_group_members m ON m.tag_id = pt.id"
            "   AND m.group_id = g.id AND m.left_at IS NULL"
            " WHERE g.id = ?",
            (group_id,),
        ).fetchone()

    def _require_group(self, connection: sqlite3.Connection, group_id: int) -> sqlite3.Row:
        row = self._group_row(connection, group_id)
        if row is None:
            raise DiaryValidationError(f"tag 组不存在或已合并：{group_id}")
        return row

    @staticmethod
    def _active_group_count(
        connection: sqlite3.Connection, summary_id: int
    ) -> int:
        row = connection.execute(
            "SELECT COUNT(DISTINCT m.group_id) AS n"
            " FROM summary_tags st"
            " JOIN tag_group_members m ON m.tag_id = st.tag_id"
            "   AND m.left_at IS NULL"
            " WHERE st.summary_id = ?",
            (summary_id,),
        ).fetchone()
        return int(row["n"] or 0)

    @staticmethod
    def _record_group_event(
        connection: sqlite3.Connection,
        group_id: int,
        event_type: str,
        *,
        old_name: str = "",
        new_name: str = "",
        old_category: str = "",
        new_category: str = "",
        old_tag_id: int | None = None,
        new_tag_id: int | None = None,
        now: str | None = None,
    ) -> None:
        connection.execute(
            "INSERT INTO tag_group_events"
            " (group_id, event_type, old_name, new_name, old_category,"
            "  new_category, old_tag_id, new_tag_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                group_id,
                event_type,
                old_name,
                new_name,
                old_category,
                new_category,
                old_tag_id,
                new_tag_id,
                now or _now(),
            ),
        )

    def _ensure_group(
        self,
        connection: sqlite3.Connection,
        name: object,
        category: object | None = None,
        *,
        state: object | None = "pending",
        now: str | None = None,
    ) -> int:
        raw_name = str(name).strip()
        if not raw_name:
            raise DiaryValidationError("tag 名称不能为空")
        category_value = normalize_tag_category(category)
        state_value = normalize_state(state)
        timestamp = now or _now()
        existing_group = self._group_for_name(connection, raw_name)
        if existing_group is not None:
            return existing_group
        tag = connection.execute(
            "SELECT id, name, category, state FROM tags"
            " WHERE name = ? COLLATE NOCASE",
            (raw_name,),
        ).fetchone()
        if tag is not None:
            group_name = str(tag["name"])
            group_category = str(tag["category"] or category_value)
            group_state = str(tag["state"] or state_value)
            cursor = connection.execute(
                "INSERT INTO tag_groups(name, category, created_at, updated_at)"
                " VALUES (?, ?, ?, ?)",
                (group_name, group_category, timestamp, timestamp),
            )
            group_id = int(cursor.lastrowid)
            connection.execute(
                "INSERT INTO tag_group_members(group_id, tag_id, joined_at)"
                " VALUES (?, ?, ?)",
                (group_id, int(tag["id"]), timestamp),
            )
            return group_id
        cursor = connection.execute(
            "INSERT INTO tags(name, category, state, created_at)"
            " VALUES (?, ?, ?, ?)",
            (raw_name, category_value, state_value, timestamp),
        )
        tag_id = int(cursor.lastrowid)
        cursor = connection.execute(
            "INSERT INTO tag_groups(name, category, created_at, updated_at)"
            " VALUES (?, ?, ?, ?)",
            (raw_name, category_value, timestamp, timestamp),
        )
        group_id = int(cursor.lastrowid)
        connection.execute(
            "INSERT INTO tag_group_members(group_id, tag_id, joined_at)"
            " VALUES (?, ?, ?)",
            (group_id, tag_id, timestamp),
        )
        return group_id

    def _merge_groups(
        self,
        connection: sqlite3.Connection,
        source_group_id: int,
        target_group_id: int,
    ) -> None:
        if source_group_id == target_group_id:
            return
        source = self._require_group(connection, source_group_id)
        target = self._require_group(connection, target_group_id)
        now = _now()
        memberships = connection.execute(
            "SELECT id, tag_id FROM tag_group_members"
            " WHERE group_id = ? AND left_at IS NULL",
            (source_group_id,),
        ).fetchall()
        for membership in memberships:
            connection.execute(
                "UPDATE tag_group_members SET left_at = ? WHERE id = ?",
                (now, int(membership["id"])),
            )
            connection.execute(
                "INSERT INTO tag_group_members(group_id, tag_id, joined_at)"
                " VALUES (?, ?, ?)",
                (target_group_id, int(membership["tag_id"]), now),
            )
        connection.execute(
            "INSERT INTO tag_group_merges"
            " (source_group_id, target_group_id, source_name, target_name, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                source_group_id,
                target_group_id,
                str(source["name"]),
                str(target["name"]),
                now,
            ),
        )
        connection.execute(
            "UPDATE tag_merge_suggestions SET state = 'dismissed', updated_at = ?"
            " WHERE state = 'pending'"
            " AND (source_group_id IN (?, ?) OR target_group_id IN (?, ?))",
            (now, source_group_id, target_group_id, source_group_id, target_group_id),
        )

    def _migrate_v1(self, connection: sqlite3.Connection) -> None:
        tables = self._table_names(connection)
        now = _now()
        if "entry_tags" in tables:
            connection.execute(
                "UPDATE tags SET state = 'confirmed'"
                " WHERE id IN"
                " (SELECT tag_id FROM entry_tags WHERE state = 'confirmed')"
            )
        if "tags" in tables:
            tags = connection.execute(
                "SELECT name, category, state FROM tags"
            ).fetchall()
            for tag in tags:
                self._ensure_group(
                    connection,
                    str(tag["name"]),
                    str(tag["category"] or "theme"),
                    state=str(tag["state"] or "pending"),
                    now=now,
                )
        if "tag_aliases" in tables:
            aliases = connection.execute(
                "SELECT alias, tag_id, created_at FROM tag_aliases"
            ).fetchall()
            for alias_row in aliases:
                alias = str(alias_row["alias"])
                target_tag = connection.execute(
                    "SELECT name FROM tags WHERE id = ?", (int(alias_row["tag_id"]),)
                ).fetchone()
                if target_tag is None:
                    continue
                target_group_id = self._group_for_name(connection, str(target_tag["name"]))
                if target_group_id is None:
                    continue
                existing_group_id = self._group_for_name(connection, alias)
                if existing_group_id is not None:
                    if existing_group_id != target_group_id:
                        self._merge_groups(connection, existing_group_id, target_group_id)
                    continue
                target_group = self._group_row(connection, target_group_id)
                if target_group is None:
                    continue
                cursor = connection.execute(
                    "INSERT INTO tags(name, category, state, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        alias,
                        str(target_group["category"]),
                        str(target_group["state"]),
                        str(alias_row["created_at"] or now),
                    ),
                )
                connection.execute(
                    "INSERT INTO tag_group_members(group_id, tag_id, joined_at)"
                    " VALUES (?, ?, ?)",
                    (target_group_id, int(cursor.lastrowid), now),
                )
        migrated: dict[str, int] = {}
        if "entries" in tables:
            entries = connection.execute(
                "SELECT date, summary, summary_state FROM entries"
            ).fetchall()
            for entry in entries:
                day = str(entry["date"])
                body = str(entry["summary"] or "")
                legacy_state = str(entry["summary_state"] or "none")
                summary_id: int | None = None
                if body.strip() or legacy_state in ("pending", "confirmed"):
                    state = "confirmed" if legacy_state == "confirmed" else "pending"
                    cursor = connection.execute(
                        "INSERT INTO summary_items"
                        " (entry_date, kind, body, state, source, created_at, updated_at)"
                        " VALUES (?, 'event', ?, ?, 'legacy', ?, ?)",
                        (day, body, state, now, now),
                    )
                    summary_id = int(cursor.lastrowid)
                if "entry_tags" not in tables:
                    continue
                links = connection.execute(
                    "SELECT tag_id, state, source, created_at FROM entry_tags"
                    " WHERE entry_date = ?",
                    (day,),
                ).fetchall()
                if links and summary_id is None:
                    cursor = connection.execute(
                        "INSERT INTO summary_items"
                        " (entry_date, kind, body, state, source, created_at, updated_at)"
                        " VALUES (?, 'event', '', 'pending', 'legacy-tags', ?, ?)",
                        (day, now, now),
                    )
                    summary_id = int(cursor.lastrowid)
                if summary_id is not None:
                    migrated[day] = summary_id
                for link in links:
                    connection.execute(
                        "INSERT OR IGNORE INTO summary_tags"
                        " (summary_id, tag_id, state, source, created_at)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (
                            summary_id,
                            int(link["tag_id"]),
                            str(link["state"] or "pending"),
                            str(link["source"] or "legacy"),
                            str(link["created_at"] or now),
                        ),
                    )
        connection.execute("DROP TABLE IF EXISTS entry_tags")
        connection.execute("DROP TABLE IF EXISTS tag_aliases")

    def _ensure_v2_columns(self, connection: sqlite3.Connection) -> None:
        if "tag_summary_sources" in self._table_names(connection):
            columns = self._column_names(connection, "tag_summary_sources")
            if "summary_updated_at" not in columns:
                connection.execute(
                    "ALTER TABLE tag_summary_sources"
                    " ADD COLUMN summary_updated_at TEXT NOT NULL DEFAULT ''"
                )

    @staticmethod
    def _drop_summary_archive(connection: sqlite3.Connection) -> None:
        connection.execute("DROP TABLE IF EXISTS summary_revision_tags")
        connection.execute("DROP TABLE IF EXISTS summary_revisions")

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version > _SCHEMA_VERSION:
            raise sqlite3.DatabaseError(
                f"diem database schema {version} is newer than supported {_SCHEMA_VERSION}"
            )
        tables = self._table_names(connection)
        if version == 0 and "entries" not in tables:
            connection.executescript(_SCHEMA)
            connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            return
        if version == _SCHEMA_VERSION:
            connection.executescript(_SCHEMA)
            self._ensure_v2_columns(connection)
            return
        if version >= 2:
            connection.executescript(_SCHEMA)
            self._ensure_v2_columns(connection)
            self._drop_summary_archive(connection)
            connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
            return
        if "tags" in tables:
            columns = self._column_names(connection, "tags")
            if "category" not in columns:
                connection.execute(
                    "ALTER TABLE tags ADD COLUMN category TEXT NOT NULL DEFAULT 'theme'"
                )
            if "state" not in columns:
                connection.execute(
                    "ALTER TABLE tags ADD COLUMN state TEXT NOT NULL DEFAULT 'pending'"
                )
        connection.executescript(_SCHEMA)
        self._migrate_v1(connection)
        self._ensure_v2_columns(connection)
        self._drop_summary_archive(connection)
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

    def _remove_cache_file(self, day: date) -> None:
        path = self.cache_path(day)
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            self.last_error = f"清理空日记缓存 {path} 失败：{exc}"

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
            row = connection.execute(
                "SELECT state, text FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
            if row is None:
                raise KeyError(day)
            if row["state"] != "open":
                raise DiarySealedError(f"{day.isoformat()} 已封存，不能修改")
            connection.execute(
                "UPDATE entries"
                " SET body = ?, text = ?, has_content = ?, updated_at = ?"
                " WHERE date = ?",
                (body, text, 1 if has_content else 0, _now(), day.isoformat()),
            )
            if str(row["text"]) != text:
                connection.execute(
                    "DELETE FROM summary_items WHERE entry_date = ?",
                    (day.isoformat(),),
                )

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

    # ------------------------------------------------------------------
    # Calendar events

    @staticmethod
    def _calendar_event_payload(row: sqlite3.Row) -> dict[str, object]:
        return {
            "id": int(row["id"]),
            "day": date.fromisoformat(str(row["entry_date"])),
            "title": str(row["title"]),
            "start_time": str(row["start_time"] or ""),
            "end_time": str(row["end_time"] or ""),
            "note": str(row["note"] or ""),
            "created_at": str(row["created_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
        }

    @staticmethod
    def _normalize_event_values(
        title: object | None,
        start_time: object | None,
        end_time: object | None,
        note: object | None,
    ) -> tuple[str, str, str, str]:
        title_text = str(title or "").strip()
        if not title_text:
            raise DiaryValidationError("事件标题不能为空")
        start_value = normalize_clock_time(start_time)
        end_value = normalize_clock_time(end_time)
        if end_value and not start_value:
            raise DiaryValidationError("填写结束时间时也需要填写开始时间")
        if start_value and end_value and end_value < start_value:
            raise DiaryValidationError("结束时间不能早于开始时间")
        return title_text, start_value, end_value, str(note or "").strip()

    def calendar_events(self, day: date) -> list[dict[str, object]]:
        """Return all events for *day*, all-day items before timed ones."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM calendar_events WHERE entry_date = ?"
                " ORDER BY CASE WHEN start_time = '' THEN 0 ELSE 1 END,"
                " start_time, id",
                (day.isoformat(),),
            ).fetchall()
        return [self._calendar_event_payload(row) for row in rows]

    def calendar_event_dates(self, start: date, end: date) -> set[date]:
        """Return dates with at least one event inside range [start, end]."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT entry_date FROM calendar_events"
                " WHERE entry_date >= ? AND entry_date <= ?",
                (start.isoformat(), end.isoformat()),
            ).fetchall()
        return {date.fromisoformat(str(row["entry_date"])) for row in rows}

    def add_calendar_event(
        self,
        day: date,
        title: object | None,
        *,
        start_time: object | None = "",
        end_time: object | None = "",
        note: object | None = "",
    ) -> int:
        title_text, start_value, end_value, note_text = (
            self._normalize_event_values(title, start_time, end_time, note)
        )
        self.ensure_ready()
        now = _now()
        with self._connect() as connection:
            cursor = connection.execute(
                "INSERT INTO calendar_events"
                " (entry_date, title, start_time, end_time, note,"
                " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    day.isoformat(),
                    title_text,
                    start_value,
                    end_value,
                    note_text,
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid)

    def update_calendar_event(
        self,
        event_id: int,
        *,
        title: object | None,
        start_time: object | None = "",
        end_time: object | None = "",
        note: object | None = "",
    ) -> None:
        title_text, start_value, end_value, note_text = (
            self._normalize_event_values(title, start_time, end_time, note)
        )
        self.ensure_ready()
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE calendar_events SET title = ?, start_time = ?,"
                " end_time = ?, note = ?, updated_at = ? WHERE id = ?",
                (
                    title_text,
                    start_value,
                    end_value,
                    note_text,
                    _now(),
                    int(event_id),
                ),
            )
            if cursor.rowcount == 0:
                raise DiaryValidationError(f"事件不存在：{event_id}")

    def delete_calendar_event(self, event_id: int) -> None:
        self.ensure_ready()
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM calendar_events WHERE id = ?",
                (int(event_id),),
            )
            if cursor.rowcount == 0:
                raise DiaryValidationError(f"事件不存在：{event_id}")

    @staticmethod
    def _summary_tag_rows(
        connection: sqlite3.Connection, summary_id: int
    ) -> list[sqlite3.Row]:
        return connection.execute(
            "SELECT st.tag_id, st.state AS link_state, st.source AS link_source,"
            " t.name AS tag_name,"
            " g.id AS group_id, g.name AS group_name, g.category AS group_category,"
            " pt.id AS primary_tag_id, pt.state AS tag_state,"
            " CASE WHEN t.id = pt.id THEN 1 ELSE 0 END AS is_primary"
            " FROM summary_tags st"
            " JOIN tags t ON t.id = st.tag_id"
            " JOIN tag_group_members m ON m.tag_id = t.id AND m.left_at IS NULL"
            " JOIN tag_groups g ON g.id = m.group_id"
            " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
            " JOIN tag_group_members pm ON pm.tag_id = pt.id"
            "   AND pm.group_id = g.id AND pm.left_at IS NULL"
            " WHERE st.summary_id = ?"
            " ORDER BY g.name COLLATE NOCASE,"
            "   CASE WHEN t.id = pt.id THEN 0 ELSE 1 END,"
            "   t.name COLLATE NOCASE",
            (summary_id,),
        ).fetchall()

    @staticmethod
    def _summary_payload(
        row: sqlite3.Row, tag_rows: Iterable[sqlite3.Row]
    ) -> dict[str, object]:
        grouped: dict[int, list[sqlite3.Row]] = {}
        for tag in tag_rows:
            grouped.setdefault(int(tag["group_id"]), []).append(tag)
        tags: list[dict[str, object]] = []
        for group_id, group_tags in grouped.items():
            chosen = next(
                (tag for tag in group_tags if bool(tag["is_primary"])),
                group_tags[0],
            )
            link_state = (
                "confirmed"
                if all(str(tag["link_state"]) == "confirmed" for tag in group_tags)
                else "pending"
            )
            tags.append(
                {
                    "tag_id": int(chosen["tag_id"]),
                    "name": str(chosen["group_name"]),
                    "tag_name": str(chosen["tag_name"]),
                    "group_id": group_id,
                    "group_name": str(chosen["group_name"]),
                    "category": str(chosen["group_category"]),
                    "tag_state": str(chosen["tag_state"]),
                    "link_state": link_state,
                    "primary_tag_id": int(chosen["primary_tag_id"]),
                    "is_primary": bool(chosen["is_primary"]),
                }
            )
        return {
            "id": int(row["id"]),
            "day": date.fromisoformat(str(row["entry_date"])),
            "kind": str(row["kind"]),
            "body": str(row["body"]),
            "state": str(row["state"]),
            "source": str(row["source"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "tags": tags,
        }

    def _summary_row(
        self, connection: sqlite3.Connection, summary_id: int
    ) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM summary_items WHERE id = ?", (summary_id,)
        ).fetchone()
        if row is None:
            raise KeyError(summary_id)
        return row

    @staticmethod
    def _summary_entry_state(
        connection: sqlite3.Connection, summary_id: int
    ) -> tuple[date, str]:
        row = connection.execute(
            "SELECT e.date AS date, e.state AS state"
            " FROM summary_items si JOIN entries e ON e.date = si.entry_date"
            " WHERE si.id = ?",
            (summary_id,),
        ).fetchone()
        if row is None:
            raise KeyError(summary_id)
        return date.fromisoformat(str(row["date"])), str(row["state"])

    def _summary_is_sealed(
        self, connection: sqlite3.Connection, summary_id: int
    ) -> bool:
        return self._summary_entry_state(connection, summary_id)[1] == "sealed"

    @staticmethod
    def _tag_group_in_use(
        connection: sqlite3.Connection, group_id: int
    ) -> bool:
        row = connection.execute(
            "SELECT 1 FROM summary_tags st"
            " JOIN tag_group_members m ON m.tag_id = st.tag_id"
            "   AND m.left_at IS NULL"
            " WHERE m.group_id = ? LIMIT 1",
            (group_id,),
        ).fetchone()
        return row is not None

    @staticmethod
    def _tag_group_sealed_use(
        connection: sqlite3.Connection, group_id: int
    ) -> bool:
        row = connection.execute(
            "SELECT 1 FROM summary_tags st"
            " JOIN tag_group_members m ON m.tag_id = st.tag_id"
            "   AND m.group_id = ? AND m.left_at IS NULL"
            " JOIN summary_items si ON si.id = st.summary_id"
            " JOIN entries e ON e.date = si.entry_date"
            " WHERE e.state = 'sealed' LIMIT 1",
            (group_id,),
        ).fetchone()
        return row is not None

    def _tag_group_payload(
        self, connection: sqlite3.Connection, group_id: int
    ) -> dict[str, object] | None:
        row = self._group_row(connection, group_id)
        if row is None:
            return None
        members = connection.execute(
            "SELECT t.id, t.name, t.category, t.state, m.joined_at"
            " FROM tag_group_members m JOIN tags t ON t.id = m.tag_id"
            " WHERE m.group_id = ? AND m.left_at IS NULL"
            " ORDER BY t.name COLLATE NOCASE",
            (group_id,),
        ).fetchall()
        return {
            "id": group_id,
            "group_id": group_id,
            "name": str(row["name"]),
            "category": str(row["category"]),
            "state": str(row["state"]),
            "primary_tag_id": int(row["primary_tag_id"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "members": [
                {
                    "tag_id": int(member["id"]),
                    "name": str(member["name"]),
                    "category": str(member["category"]),
                    "state": str(member["state"]),
                    "joined_at": str(member["joined_at"]),
                    "is_primary": int(member["id"])
                    == int(row["primary_tag_id"]),
                }
                for member in members
            ],
            "occurrence_count": self._confirmed_occurrence_count(
                connection, group_id, str(row["state"])
            ),
            "in_use": self._tag_group_in_use(connection, group_id),
            "sealed_use": self._tag_group_sealed_use(connection, group_id),
            "aliases": [
                str(member["name"])
                for member in members
                if int(member["id"]) != int(row["primary_tag_id"])
            ],
        }

    @staticmethod
    def _confirmed_occurrence_count(
        connection: sqlite3.Connection,
        group_id: int,
        state: str,
        *,
        sealed_only: bool = False,
    ) -> int:
        if state != "confirmed":
            return 0
        sealed_join = (
            " JOIN entries e ON e.date = si.entry_date AND e.state = 'sealed'"
            if sealed_only
            else ""
        )
        row = connection.execute(
            "SELECT COUNT(DISTINCT si.id) AS n"
            " FROM summary_items si"
            + sealed_join
            + " JOIN summary_tags st ON st.summary_id = si.id"
            "   AND st.state = 'confirmed'"
            " JOIN tag_group_members m ON m.tag_id = st.tag_id"
            "   AND m.group_id = ? AND m.left_at IS NULL"
            " WHERE si.state = 'confirmed'",
            (group_id,),
        ).fetchone()
        return int(row["n"] or 0)

    @staticmethod
    def _confirmed_summary_ids(
        connection: sqlite3.Connection,
        group_id: int,
        state: str,
        *,
        sealed_only: bool = False,
    ) -> list[int]:
        if state != "confirmed":
            return []
        sealed_join = (
            " JOIN entries e ON e.date = si.entry_date AND e.state = 'sealed'"
            if sealed_only
            else ""
        )
        rows = connection.execute(
            "SELECT DISTINCT si.id FROM summary_items si"
            + sealed_join
            + " JOIN summary_tags st ON st.summary_id = si.id"
            "   AND st.state = 'confirmed'"
            " JOIN tag_group_members m ON m.tag_id = st.tag_id"
            "   AND m.group_id = ? AND m.left_at IS NULL"
            " WHERE si.state = 'confirmed'"
            " ORDER BY si.entry_date, si.id",
            (group_id,),
        ).fetchall()
        return [int(row["id"]) for row in rows]

    @staticmethod
    def _summary_rows_for_tag_ids(
        connection: sqlite3.Connection, tag_ids: Iterable[int]
    ) -> list[sqlite3.Row]:
        ids = sorted({int(tag_id) for tag_id in tag_ids})
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        return connection.execute(
            "SELECT DISTINCT si.* FROM summary_items si"
            " JOIN summary_tags st ON st.summary_id = si.id"
            f" WHERE st.tag_id IN ({marks})"
            " ORDER BY si.entry_date DESC, si.id ASC",
            tuple(ids),
        ).fetchall()

    @staticmethod
    def _confirmed_count_for_tags(
        connection: sqlite3.Connection,
        tag_ids: Iterable[int],
        state: str,
    ) -> int:
        ids = sorted({int(tag_id) for tag_id in tag_ids})
        if state != "confirmed" or not ids:
            return 0
        marks = ",".join("?" for _ in ids)
        row = connection.execute(
            "SELECT COUNT(DISTINCT si.id) AS n FROM summary_items si"
            " JOIN summary_tags st ON st.summary_id = si.id"
            f" WHERE st.state = 'confirmed' AND st.tag_id IN ({marks})"
            "   AND si.state = 'confirmed'",
            tuple(ids),
        ).fetchone()
        return int(row["n"] or 0)

    def _history_node(
        self,
        connection: sqlite3.Connection,
        group_id: int,
        *,
        current: bool = False,
        seen: set[int] | None = None,
    ) -> dict[str, object] | None:
        if seen is None:
            seen = set()
        if group_id in seen:
            return None
        seen.add(group_id)
        group = connection.execute(
            "SELECT * FROM tag_groups WHERE id = ?", (group_id,)
        ).fetchone()
        if group is None:
            return None
        membership_rows = connection.execute(
            "SELECT m.id AS membership_id, m.joined_at, m.left_at,"
            " t.id AS tag_id, t.name, t.category, t.state"
            " FROM tag_group_members m JOIN tags t ON t.id = m.tag_id"
            " WHERE m.group_id = ? ORDER BY m.id",
            (group_id,),
        ).fetchall()
        active_rows = [
            row for row in membership_rows if row["left_at"] is None
        ]
        member_rows = active_rows if current else membership_rows
        group_name = str(group["name"])
        primary = next(
            (
                row
                for row in member_rows
                if str(row["name"]).casefold() == group_name.casefold()
            ),
            None,
        )
        primary_id = None if primary is None else int(primary["tag_id"])
        state = "" if primary is None else str(primary["state"])
        tag_ids = sorted({int(row["tag_id"]) for row in member_rows})

        event_rows = connection.execute(
            "SELECT * FROM tag_group_events WHERE group_id = ? ORDER BY id",
            (group_id,),
        ).fetchall()
        events = [
            {
                "id": int(row["id"]),
                "group_id": int(row["group_id"]),
                "event_type": str(row["event_type"]),
                "old_name": str(row["old_name"]),
                "new_name": str(row["new_name"]),
                "old_category": str(row["old_category"]),
                "new_category": str(row["new_category"]),
                "old_tag_id": (
                    None if row["old_tag_id"] is None else int(row["old_tag_id"])
                ),
                "new_tag_id": (
                    None if row["new_tag_id"] is None else int(row["new_tag_id"])
                ),
                "created_at": str(row["created_at"]),
            }
            for row in event_rows
        ]
        version_rows = connection.execute(
            "SELECT * FROM tag_summary_versions"
            " WHERE group_id = ? ORDER BY id DESC",
            (group_id,),
        ).fetchall()
        versions = [
            {
                "id": int(row["id"]),
                "group_id": int(row["group_id"]),
                "body": str(row["body"]),
                "source_count": int(row["source_count"]),
                "last_checked_count": int(row["last_checked_count"]),
                "source": str(row["source"]),
                "created_at": str(row["created_at"]),
            }
            for row in version_rows
        ]
        timeline = [
            self._summary_payload(
                row, self._summary_tag_rows(connection, int(row["id"]))
            )
            for row in self._summary_rows_for_tag_ids(connection, tag_ids)
        ]
        members = [
            {
                "tag_id": int(row["tag_id"]),
                "name": str(row["name"]),
                "category": str(row["category"]),
                "state": str(row["state"]),
                "joined_at": str(row["joined_at"]),
                "left_at": (
                    None if row["left_at"] is None else str(row["left_at"])
                ),
                "is_primary": (
                    primary_id is not None
                    and int(row["tag_id"]) == primary_id
                ),
            }
            for row in member_rows
        ]
        alias_branches = [
            {
                "name": member["name"],
                "tag_id": member["tag_id"],
                "joined_at": member["joined_at"],
                "left_at": member["left_at"],
                "timeline": [
                    self._summary_payload(
                        row,
                        self._summary_tag_rows(
                            connection, int(row["id"])
                        ),
                    )
                    for row in self._summary_rows_for_tag_ids(
                        connection, [int(member["tag_id"])]
                    )
                ],
            }
            for member in members
            if not bool(member["is_primary"])
        ]
        children: list[dict[str, object]] = []
        merge_rows = connection.execute(
            "SELECT * FROM tag_group_merges"
            " WHERE target_group_id = ? ORDER BY id",
            (group_id,),
        ).fetchall()
        for merge in merge_rows:
            child = self._history_node(
                connection,
                int(merge["source_group_id"]),
                current=False,
                seen=seen,
            )
            if child is not None:
                child["merged_at"] = str(merge["created_at"])
                child["merged_into"] = str(merge["target_name"])
                children.append(child)

        return {
            "group_id": group_id,
            "name": group_name,
            "category": str(group["category"]),
            "state": state,
            "is_current": current,
            "created_at": str(group["created_at"]),
            "updated_at": str(group["updated_at"]),
            "primary_tag_id": primary_id,
            "occurrence_count": self._confirmed_count_for_tags(
                connection, tag_ids, state
            ),
            "members": members,
            "aliases": [
                member for member in members if not bool(member["is_primary"])
            ],
            "alias_branches": alias_branches,
            "events": events,
            "versions": versions,
            "tag_summary": versions[0] if versions else None,
            "timeline": timeline,
            "children": children,
        }

    def _resolve_group(
        self,
        connection: sqlite3.Connection,
        tag: object,
        *,
        create: bool = False,
        category: object | None = None,
    ) -> int:
        if isinstance(tag, bool):
            raise DiaryValidationError("tag 必须是名称或组 id")
        if isinstance(tag, int):
            return int(self._require_group(connection, tag)["id"])
        if isinstance(tag, str):
            name = tag.strip()
            if not name:
                raise DiaryValidationError("tag 名称不能为空")
            group_id = self._group_for_name(connection, name)
            if group_id is None and create:
                group_id = self._ensure_group(connection, name, category)
            if group_id is None:
                raise DiaryValidationError(f"tag 不存在：{name}")
            return group_id
        raise DiaryValidationError("tag 必须是名称或组 id")

    def summaries(self, day: date | None = None) -> list[dict[str, object]]:
        """Return summary items, optionally for a single day."""

        self.ensure_ready()
        with self._connect() as connection:
            if day is None:
                rows = connection.execute(
                    "SELECT * FROM summary_items"
                    " ORDER BY entry_date DESC, id ASC"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM summary_items WHERE entry_date = ?"
                    " ORDER BY id ASC",
                    (day.isoformat(),),
                ).fetchall()
            return [
                self._summary_payload(
                    row, self._summary_tag_rows(connection, int(row["id"]))
                )
                for row in rows
            ]

    def summary_item(self, summary_id: int) -> dict[str, object] | None:
        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM summary_items WHERE id = ?", (summary_id,)
            ).fetchone()
            if row is None:
                return None
            return self._summary_payload(
                row, self._summary_tag_rows(connection, summary_id)
            )

    def create_summary(
        self,
        day: date,
        kind: object,
        body: object,
        tags: Iterable[object] | str,
        *,
        state: object = "pending",
        source: object = "",
    ) -> int:
        """Create a summary and its required tag associations."""

        self.ensure_ready()
        kind_value = normalize_summary_kind(kind)
        state_value = normalize_state(state)
        body_value = str(body)
        if not body_value.strip():
            raise DiaryValidationError("总结正文不能为空")
        tag_specs = [tags] if isinstance(tags, str) else list(tags)
        if not tag_specs:
            raise DiaryInvariantError("每条总结至少需要一个 tag")
        now = _now()
        with self._connect() as connection:
            entry = connection.execute(
                "SELECT has_content FROM entries WHERE date = ?",
                (day.isoformat(),),
            ).fetchone()
            if entry is None:
                raise KeyError(day)
            if not entry["has_content"]:
                raise DiaryInvariantError("空白日记不需要总结")
            cursor = connection.execute(
                "INSERT INTO summary_items"
                " (entry_date, kind, body, state, source, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    day.isoformat(),
                    kind_value,
                    body_value,
                    state_value,
                    str(source),
                    now,
                    now,
                ),
            )
            summary_id = int(cursor.lastrowid)
            linked_groups: set[int] = set()
            for spec in tag_specs:
                if isinstance(spec, (tuple, list)) and len(spec) == 2:
                    name, category = spec
                elif isinstance(spec, (tuple, list)):
                    raise DiaryValidationError("tag 条目应为名称或 (名称, 分类)")
                else:
                    name, category = spec, None
                group_id = self._ensure_group(connection, name, category, now=now)
                if group_id in linked_groups:
                    continue
                linked_groups.add(group_id)
                group = self._require_group(connection, group_id)
                connection.execute(
                    "INSERT OR IGNORE INTO summary_tags"
                    " (summary_id, tag_id, state, source, created_at)"
                    " VALUES (?, ?, 'pending', ?, ?)",
                    (summary_id, int(group["primary_tag_id"]), str(source), now),
                )
            if not linked_groups:
                raise DiaryInvariantError("每条总结至少需要一个 tag")
        return summary_id

    def update_summary(
        self,
        summary_id: int,
        *,
        kind: object | None = None,
        body: object | None = None,
        source: object = "user",
    ) -> bool:
        """Edit a summary; any content edit returns it to the pending queue."""

        self.ensure_ready()
        new_kind = None if kind is None else normalize_summary_kind(kind)
        new_body = None if body is None else str(body)
        if new_body is not None and not new_body.strip():
            raise DiaryValidationError("总结正文不能为空")
        with self._connect() as connection:
            row = self._summary_row(connection, summary_id)
            kind_value = str(row["kind"]) if new_kind is None else new_kind
            body_value = str(row["body"]) if new_body is None else new_body
            if kind_value == str(row["kind"]) and body_value == str(row["body"]):
                return False
            now = _now()
            connection.execute(
                "UPDATE summary_items"
                " SET kind = ?, body = ?, state = 'pending', source = ?, updated_at = ?"
                " WHERE id = ?",
                (kind_value, body_value, str(source), now, summary_id),
            )
            return True

    def set_summary_state(self, summary_id: int, state: object) -> None:
        self.ensure_ready()
        value = normalize_state(state)
        with self._connect() as connection:
            self._summary_row(connection, summary_id)
            if value == "confirmed" and not self._summary_is_sealed(
                connection, summary_id
            ):
                day, _ = self._summary_entry_state(connection, summary_id)
                raise DiarySealedError(
                    f"{day.isoformat()} 尚未封存，AI 整理仅供预览"
                )
            connection.execute(
                "UPDATE summary_items SET state = ?, updated_at = ? WHERE id = ?",
                (value, _now(), summary_id),
            )

    def delete_summary(self, summary_id: int) -> None:
        self.ensure_ready()
        with self._connect() as connection:
            row = self._summary_row(connection, summary_id)
            entry = connection.execute(
                "SELECT has_content FROM entries WHERE date = ?",
                (str(row["entry_date"]),),
            ).fetchone()
            count = int(
                connection.execute(
                    "SELECT COUNT(*) AS n FROM summary_items WHERE entry_date = ?",
                    (str(row["entry_date"]),),
                ).fetchone()["n"]
            )
            if entry is not None and bool(entry["has_content"]) and count <= 1:
                raise DiaryInvariantError("有内容的日记至少需要保留一条总结")
            connection.execute(
                "DELETE FROM summary_items WHERE id = ?", (summary_id,)
            )

    def add_summary_tag(
        self,
        summary_id: int,
        tag: object,
        category: object | None = None,
        *,
        state: object = "pending",
        source: object = "",
    ) -> bool:
        self.ensure_ready()
        link_state = normalize_state(state)
        with self._connect() as connection:
            self._summary_row(connection, summary_id)
            group_id = self._resolve_group(
                connection, tag, create=True, category=category
            )
            existing = connection.execute(
                "SELECT 1 FROM summary_tags st"
                " JOIN tag_group_members m ON m.tag_id = st.tag_id"
                "   AND m.group_id = ? AND m.left_at IS NULL"
                " WHERE st.summary_id = ? LIMIT 1",
                (group_id, summary_id),
            ).fetchone()
            if existing is not None:
                return False
            group = self._require_group(connection, group_id)
            connection.execute(
                "INSERT OR IGNORE INTO summary_tags"
                " (summary_id, tag_id, state, source, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    summary_id,
                    int(group["primary_tag_id"]),
                    link_state,
                    str(source),
                    _now(),
                ),
            )
            return True

    def remove_summary_tag(self, summary_id: int, tag: object) -> int:
        self.ensure_ready()
        with self._connect() as connection:
            self._summary_row(connection, summary_id)
            group_id = self._resolve_group(connection, tag)
            rows = connection.execute(
                "SELECT st.tag_id FROM summary_tags st"
                " JOIN tag_group_members m ON m.tag_id = st.tag_id"
                "   AND m.group_id = ? AND m.left_at IS NULL"
                " WHERE st.summary_id = ?",
                (group_id, summary_id),
            ).fetchall()
            if not rows:
                return 0
            if self._active_group_count(connection, summary_id) <= 1:
                raise DiaryInvariantError("每条总结至少需要保留一个 tag")
            for row in rows:
                connection.execute(
                    "DELETE FROM summary_tags"
                    " WHERE summary_id = ? AND tag_id = ?",
                    (summary_id, int(row["tag_id"])),
                )
            return len(rows)

    def set_summary_tag_state(
        self, summary_id: int, tag: object, state: object
    ) -> int:
        self.ensure_ready()
        value = normalize_state(state)
        with self._connect() as connection:
            self._summary_row(connection, summary_id)
            if value == "confirmed" and not self._summary_is_sealed(
                connection, summary_id
            ):
                day, _ = self._summary_entry_state(connection, summary_id)
                raise DiarySealedError(
                    f"{day.isoformat()} 尚未封存，AI 整理仅供预览"
                )
            group_id = self._resolve_group(connection, tag)
            cursor = connection.execute(
                "UPDATE summary_tags SET state = ?"
                " WHERE summary_id = ? AND tag_id IN"
                " (SELECT tag_id FROM tag_group_members"
                "  WHERE group_id = ? AND left_at IS NULL)",
                (value, summary_id, group_id),
            )
            return cursor.rowcount

    def create_tag(
        self,
        name: object,
        category: object | None = "theme",
        *,
        state: object = "pending",
    ) -> int:
        """Create (or resolve) a logical tag group and return its id."""

        self.ensure_ready()
        with self._connect() as connection:
            return self._ensure_group(connection, name, category, state=state)

    def list_tags(
        self, *, include_unused: bool = False, sealed_only: bool = False
    ) -> list[dict[str, object]]:
        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT g.id FROM tag_groups g"
                " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                " JOIN tag_group_members pm ON pm.tag_id = pt.id"
                "   AND pm.group_id = g.id AND pm.left_at IS NULL"
                " WHERE EXISTS (SELECT 1 FROM tag_group_members m"
                "               WHERE m.group_id = g.id AND m.left_at IS NULL)"
                " ORDER BY g.name COLLATE NOCASE"
            ).fetchall()
            payloads = [
                self._tag_group_payload(connection, int(row["id"]))
                for row in rows
            ]
        result = [payload for payload in payloads if payload is not None]
        if sealed_only:
            result = [
                payload for payload in result if bool(payload.get("sealed_use"))
            ]
        if include_unused:
            return result
        return [payload for payload in result if bool(payload.get("in_use"))]

    def tag_group(self, group_id: int) -> dict[str, object] | None:
        self.ensure_ready()
        with self._connect() as connection:
            return self._tag_group_payload(connection, group_id)

    def day_tag_groups(self, day: date) -> list[dict[str, object]]:
        """Return the logical tags occurring on *day*, pending or confirmed."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT DISTINCT g.id FROM summary_items si"
                " JOIN summary_tags st ON st.summary_id = si.id"
                " JOIN tag_group_members m ON m.tag_id = st.tag_id"
                "   AND m.left_at IS NULL"
                " JOIN tag_groups g ON g.id = m.group_id"
                " WHERE si.entry_date = ?"
                " ORDER BY g.name COLLATE NOCASE",
                (day.isoformat(),),
            ).fetchall()
            payloads = [
                self._tag_group_payload(connection, int(row["id"]))
                for row in rows
            ]
        return [payload for payload in payloads if payload is not None]

    def delete_tag(self, group_id: int) -> None:
        """Delete a logical tag unless a summary would lose its last tag."""

        self.ensure_ready()
        with self._connect() as connection:
            self._require_group(connection, group_id)
            members = connection.execute(
                "SELECT tag_id FROM tag_group_members"
                " WHERE group_id = ? AND left_at IS NULL",
                (group_id,),
            ).fetchall()
            tag_ids = [int(row["tag_id"]) for row in members]
            summaries = connection.execute(
                "SELECT DISTINCT st.summary_id FROM summary_tags st"
                " JOIN tag_group_members m ON m.tag_id = st.tag_id"
                "   AND m.group_id = ? AND m.left_at IS NULL",
                (group_id,),
            ).fetchall()
            for row in summaries:
                summary_id = int(row["summary_id"])
                if self._active_group_count(connection, summary_id) <= 1:
                    raise DiaryInvariantError(
                        f"总结 {summary_id} 只包含这个 tag，不能删除"
                    )
            for tag_id in tag_ids:
                connection.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
            connection.execute("DELETE FROM tag_groups WHERE id = ?", (group_id,))

    def set_tag_category(self, group_id: int, category: object) -> None:
        self.ensure_ready()
        value = normalize_tag_category(category)
        with self._connect() as connection:
            group = self._require_group(connection, group_id)
            old_category = str(group["category"])
            if old_category == value:
                return
            now = _now()
            connection.execute(
                "UPDATE tag_groups SET category = ?, updated_at = ? WHERE id = ?",
                (value, now, group_id),
            )
            connection.execute(
                "UPDATE tags SET category = ?"
                " WHERE id IN (SELECT tag_id FROM tag_group_members"
                "              WHERE group_id = ? AND left_at IS NULL)",
                (value, group_id),
            )
            primary_id = int(group["primary_tag_id"])
            self._record_group_event(
                connection,
                group_id,
                "category",
                old_category=old_category,
                new_category=value,
                old_tag_id=primary_id,
                new_tag_id=primary_id,
                now=now,
            )

    def set_tag_state(self, group_id: int, state: object) -> None:
        self.ensure_ready()
        value = normalize_state(state)
        with self._connect() as connection:
            group = self._require_group(connection, group_id)
            if value == "confirmed":
                sealed_use = connection.execute(
                    "SELECT 1 FROM summary_tags st"
                    " JOIN tag_group_members m ON m.tag_id = st.tag_id"
                    "   AND m.group_id = ? AND m.left_at IS NULL"
                    " JOIN summary_items si ON si.id = st.summary_id"
                    " JOIN entries e ON e.date = si.entry_date"
                    " WHERE e.state = 'sealed' LIMIT 1",
                    (group_id,),
                ).fetchone()
                if sealed_use is None:
                    raise DiarySealedError("这个 tag 只出现在未封存日记中，不能确认")
            connection.execute(
                "UPDATE tags SET state = ? WHERE id = ?",
                (value, int(group["primary_tag_id"])),
            )
            connection.execute(
                "UPDATE tag_groups SET updated_at = ? WHERE id = ?",
                (_now(), group_id),
            )

    def rename_tag(self, group_id: int, name: object) -> None:
        self.ensure_ready()
        new_name = str(name).strip()
        if not new_name:
            raise DiaryValidationError("tag 名称不能为空")
        with self._connect() as connection:
            group = self._require_group(connection, group_id)
            if new_name.casefold() == str(group["name"]).casefold():
                return
            existing_group = self._group_for_name(connection, new_name)
            if existing_group is not None and existing_group != group_id:
                raise DiaryValidationError(f"tag 名称已被其他组使用：{new_name}")
            now = _now()
            tag = connection.execute(
                "SELECT id FROM tags WHERE name = ? COLLATE NOCASE",
                (new_name,),
            ).fetchone()
            if tag is None:
                cursor = connection.execute(
                    "INSERT INTO tags(name, category, state, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        new_name,
                        str(group["category"]),
                        str(group["state"]),
                        now,
                    ),
                )
                tag_id = int(cursor.lastrowid)
                connection.execute(
                    "INSERT INTO tag_group_members(group_id, tag_id, joined_at)"
                    " VALUES (?, ?, ?)",
                    (group_id, tag_id, now),
                )
            else:
                tag_id = int(tag["id"])
                connection.execute(
                    "UPDATE tags SET category = ?, state = ? WHERE id = ?",
                    (str(group["category"]), str(group["state"]), tag_id),
                )
                membership = connection.execute(
                    "SELECT 1 FROM tag_group_members"
                    " WHERE tag_id = ? AND group_id = ? AND left_at IS NULL",
                    (tag_id, group_id),
                ).fetchone()
                if membership is None:
                    connection.execute(
                        "INSERT INTO tag_group_members"
                        " (group_id, tag_id, joined_at) VALUES (?, ?, ?)",
                        (group_id, tag_id, now),
                    )
            connection.execute(
                "UPDATE tag_groups SET name = ?, updated_at = ? WHERE id = ?",
                (new_name, now, group_id),
            )
            self._record_group_event(
                connection,
                group_id,
                "rename",
                old_name=str(group["name"]),
                new_name=new_name,
                old_tag_id=int(group["primary_tag_id"]),
                new_tag_id=int(tag_id),
                now=now,
            )

    def merge_tags(self, source_group_id: int, target_group_id: int) -> None:
        self.ensure_ready()
        with self._connect() as connection:
            self._merge_groups(connection, source_group_id, target_group_id)

    def meta_value(self, key: str) -> str | None:
        self.ensure_ready()
        with self._connect() as connection:
            return self._meta_value(connection, str(key))

    def set_meta_value(self, key: str, value: object) -> None:
        self.ensure_ready()
        with self._connect() as connection:
            self._set_meta(connection, str(key), str(value))

    def add_tag_merge_suggestion(
        self,
        source_group_id: int,
        target_group_id: int,
        reason: object = "",
        *,
        source: object = "ai",
    ) -> int | None:
        """Record a pending merge suggestion without merging anything."""

        self.ensure_ready()
        if source_group_id == target_group_id:
            return None
        with self._connect() as connection:
            source_group = self._require_group(connection, source_group_id)
            target_group = self._require_group(connection, target_group_id)
            existing = connection.execute(
                "SELECT id, state FROM tag_merge_suggestions"
                " WHERE (source_group_id = ? AND target_group_id = ?)"
                "    OR (source_group_id = ? AND target_group_id = ?)"
                " ORDER BY id LIMIT 1",
                (
                    source_group_id,
                    target_group_id,
                    target_group_id,
                    source_group_id,
                ),
            ).fetchone()
            if existing is not None:
                if str(existing["state"]) == "pending":
                    return int(existing["id"])
                return None
            now = _now()
            cursor = connection.execute(
                "INSERT INTO tag_merge_suggestions"
                " (source_group_id, target_group_id, source_name, target_name,"
                "  reason, state, source, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                (
                    source_group_id,
                    target_group_id,
                    str(source_group["name"]),
                    str(target_group["name"]),
                    str(reason).strip()[:500],
                    str(source),
                    now,
                    now,
                ),
            )
            return int(cursor.lastrowid)

    def tag_merge_suggestions(
        self,
        state: object = "pending",
        *,
        include_unused: bool = False,
        sealed_only: bool = False,
    ) -> list[dict[str, object]]:
        """Return merge suggestions, skipping groups that no longer exist."""

        self.ensure_ready()
        state_value = str(state)
        if state_value not in {"pending", "accepted", "dismissed"}:
            raise DiaryValidationError(f"未知的归组建议状态：{state}")
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM tag_merge_suggestions"
                " WHERE state = ? ORDER BY id",
                (state_value,),
            ).fetchall()
            payloads: list[dict[str, object]] = []
            for row in rows:
                source_group = self._group_row(
                    connection, int(row["source_group_id"])
                )
                target_group = self._group_row(
                    connection, int(row["target_group_id"])
                )
                if source_group is None or target_group is None:
                    continue
                if not include_unused and not (
                    self._tag_group_in_use(connection, int(row["source_group_id"]))
                    and self._tag_group_in_use(connection, int(row["target_group_id"]))
                ):
                    continue
                if sealed_only and not (
                    self._tag_group_sealed_use(
                        connection, int(row["source_group_id"])
                    )
                    and self._tag_group_sealed_use(
                        connection, int(row["target_group_id"])
                    )
                ):
                    continue
                payloads.append(
                    {
                        "id": int(row["id"]),
                        "source_group_id": int(row["source_group_id"]),
                        "target_group_id": int(row["target_group_id"]),
                        "source_name": str(row["source_name"]),
                        "target_name": str(row["target_name"]),
                        "source_category": str(source_group["category"]),
                        "target_category": str(target_group["category"]),
                        "reason": str(row["reason"]),
                        "state": str(row["state"]),
                        "source": str(row["source"]),
                        "created_at": str(row["created_at"]),
                        "updated_at": str(row["updated_at"]),
                    }
                )
            return payloads

    def resolve_tag_merge_suggestion(
        self, suggestion_id: int, *, accept: bool
    ) -> bool:
        """Accept or dismiss one pending suggestion.

        Accepting performs the real merge only at this point; the user must
        explicitly confirm because an AI suggestion is never applied silently.
        """

        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM tag_merge_suggestions WHERE id = ?",
                (suggestion_id,),
            ).fetchone()
            if row is None:
                raise DiaryValidationError(f"归组建议不存在：{suggestion_id}")
            if str(row["state"]) != "pending":
                return False
            now = _now()
            if accept:
                self._merge_groups(
                    connection,
                    int(row["source_group_id"]),
                    int(row["target_group_id"]),
                )
                connection.execute(
                    "UPDATE tag_merge_suggestions"
                    " SET state = 'accepted', updated_at = ? WHERE id = ?",
                    (now, suggestion_id),
                )
            else:
                connection.execute(
                    "UPDATE tag_merge_suggestions"
                    " SET state = 'dismissed', updated_at = ? WHERE id = ?",
                    (now, suggestion_id),
                )
            return True

    def confirmed_occurrence_count(self, group_id: int) -> int:
        self.ensure_ready()
        with self._connect() as connection:
            group = self._require_group(connection, group_id)
            return self._confirmed_occurrence_count(
                connection, group_id, str(group["state"])
            )

    def tag_timeline(self, group_id: int) -> list[dict[str, object]]:
        self.ensure_ready()
        with self._connect() as connection:
            self._require_group(connection, group_id)
            rows = connection.execute(
                "SELECT si.* FROM summary_items si"
                " WHERE EXISTS ("
                "   SELECT 1 FROM summary_tags st"
                "   JOIN tag_group_members m ON m.tag_id = st.tag_id"
                "     AND m.group_id = ? AND m.left_at IS NULL"
                "   WHERE st.summary_id = si.id"
                " )"
                " ORDER BY si.entry_date DESC, si.id ASC",
                (group_id,),
            ).fetchall()
            return [
                self._summary_payload(
                    row, self._summary_tag_rows(connection, int(row["id"]))
                )
                for row in rows
            ]

    def tag_history(self, group_id: int) -> dict[str, object]:
        """Return the current branch, merged source branches and versions."""

        self.ensure_ready()
        with self._connect() as connection:
            node = self._history_node(connection, group_id, current=True)
            if node is None:
                raise DiaryValidationError(f"tag 组不存在或已合并：{group_id}")
            node["group"] = self._tag_group_payload(connection, group_id)
            versions = node.get("versions")
            version_list = versions if isinstance(versions, list) else []
            count = int(node["occurrence_count"])
            node["current_tag_summary"] = (
                version_list[0]
                if version_list and count >= TAG_SUMMARY_THRESHOLD
                else None
            )
            return node

    def tag_summary_versions(self, group_id: int) -> list[dict[str, object]]:
        self.ensure_ready()
        with self._connect() as connection:
            group_exists = connection.execute(
                "SELECT 1 FROM tag_groups WHERE id = ?", (group_id,)
            ).fetchone()
            if group_exists is None:
                raise DiaryValidationError(f"tag 组不存在：{group_id}")
            rows = connection.execute(
                "SELECT * FROM tag_summary_versions"
                " WHERE group_id = ? ORDER BY id DESC",
                (group_id,),
            ).fetchall()
            return [
                {
                    "id": int(row["id"]),
                    "group_id": int(row["group_id"]),
                    "body": str(row["body"]),
                    "source_count": int(row["source_count"]),
                    "last_checked_count": int(row["last_checked_count"]),
                    "source": str(row["source"]),
                    "created_at": str(row["created_at"]),
                }
                for row in rows
            ]

    def current_tag_summary(
        self, group_id: int, *, include_hidden: bool = False
    ) -> dict[str, object] | None:
        self.ensure_ready()
        with self._connect() as connection:
            group = self._require_group(connection, group_id)
            row = connection.execute(
                "SELECT * FROM tag_summary_versions"
                " WHERE group_id = ? ORDER BY id DESC LIMIT 1",
                (group_id,),
            ).fetchone()
            if row is None:
                return None
            count = self._confirmed_occurrence_count(
                connection, group_id, str(group["state"])
            )
            if not include_hidden and count < TAG_SUMMARY_THRESHOLD:
                return None
            return {
                "id": int(row["id"]),
                "group_id": int(row["group_id"]),
                "body": str(row["body"]),
                "source_count": int(row["source_count"]),
                "last_checked_count": int(row["last_checked_count"]),
                "source": str(row["source"]),
                "created_at": str(row["created_at"]),
            }

    def confirmed_summary_ids(
        self, group_id: int, *, sealed_only: bool = False
    ) -> list[int]:
        """Return the confirmed summary ids currently contributing to *group*."""

        self.ensure_ready()
        with self._connect() as connection:
            group = self._require_group(connection, group_id)
            return self._confirmed_summary_ids(
                connection,
                group_id,
                str(group["state"]),
                sealed_only=sealed_only,
            )

    def record_tag_summary(
        self,
        group_id: int,
        body: object,
        source_count: int,
        last_checked_count: int,
        *,
        source: object = "ai",
        source_summary_ids: Iterable[int] | None = None,
    ) -> int:
        self.ensure_ready()
        text = str(body)
        if not text.strip():
            raise DiaryValidationError("tag 总结正文不能为空")
        if source_count < 0 or last_checked_count < 0:
            raise DiaryValidationError("tag 总结计数不能为负")
        with self._connect() as connection:
            self._require_group(connection, group_id)
            now = _now()
            cursor = connection.execute(
                "INSERT INTO tag_summary_versions"
                " (group_id, body, source_count, last_checked_count, source, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    group_id,
                    text,
                    int(source_count),
                    int(last_checked_count),
                    str(source),
                    now,
                ),
            )
            version_id = int(cursor.lastrowid)
            if source_summary_ids is not None:
                for summary_id in sorted({int(value) for value in source_summary_ids}):
                    source = connection.execute(
                        "SELECT updated_at FROM summary_items WHERE id = ?",
                        (summary_id,),
                    ).fetchone()
                    if source is None:
                        continue
                    connection.execute(
                        "INSERT OR IGNORE INTO tag_summary_sources"
                        " (version_id, summary_id, summary_updated_at)"
                        " VALUES (?, ?, ?)",
                        (version_id, summary_id, str(source["updated_at"])),
                    )
            self._record_tag_summary_check(
                connection, group_id, int(last_checked_count), now=now
            )
            connection.execute(
                "UPDATE tag_groups SET updated_at = ? WHERE id = ?",
                (now, group_id),
            )
            return version_id

    def tag_summary_sources(self, version_id: int) -> list[int]:
        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT summary_id FROM tag_summary_sources"
                " WHERE version_id = ? ORDER BY summary_id",
                (int(version_id),),
            ).fetchall()
        return [int(row["summary_id"]) for row in rows]

    @staticmethod
    def _record_tag_summary_check(
        connection: sqlite3.Connection,
        group_id: int,
        checked_count: int,
        *,
        now: str | None = None,
    ) -> None:
        timestamp = now or _now()
        connection.execute(
            "INSERT INTO tag_summary_checks"
            " (group_id, checked_count, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(group_id) DO UPDATE SET"
            " checked_count = MAX(tag_summary_checks.checked_count, excluded.checked_count),"
            " updated_at = excluded.updated_at",
            (int(group_id), max(0, int(checked_count)), timestamp),
        )

    def record_tag_summary_check(self, group_id: int, checked_count: int) -> None:
        """Record a check that did not materially change the tag summary."""

        self.ensure_ready()
        if checked_count < 0:
            raise DiaryValidationError("tag 总结计数不能为负")
        with self._connect() as connection:
            self._require_group(connection, group_id)
            self._record_tag_summary_check(connection, group_id, int(checked_count))

    def tag_summary_candidates(self) -> list[dict[str, object]]:
        """Return logical tags whose summary needs a fresh AI check."""

        self.ensure_ready()
        candidates: list[dict[str, object]] = []
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT g.id, g.name, pt.state AS state FROM tag_groups g"
                " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                " JOIN tag_group_members m ON m.tag_id = pt.id"
                "   AND m.group_id = g.id AND m.left_at IS NULL"
                " WHERE EXISTS (SELECT 1 FROM tag_group_members active"
                "               WHERE active.group_id = g.id AND active.left_at IS NULL)"
                " ORDER BY g.name COLLATE NOCASE"
            ).fetchall()
            for row in rows:
                state = str(row["state"])
                count = self._confirmed_occurrence_count(
                    connection,
                    int(row["id"]),
                    state,
                    sealed_only=True,
                )
                if count < TAG_SUMMARY_THRESHOLD:
                    continue
                latest = connection.execute(
                    "SELECT * FROM tag_summary_versions"
                    " WHERE group_id = ? ORDER BY id DESC LIMIT 1",
                    (int(row["id"]),),
                ).fetchone()
                check = connection.execute(
                    "SELECT checked_count FROM tag_summary_checks WHERE group_id = ?",
                    (int(row["id"]),),
                ).fetchone()
                last_checked = max(
                    int(latest["last_checked_count"]) if latest is not None else 0,
                    int(check["checked_count"]) if check is not None else 0,
                )
                current_ids = set(
                    self._confirmed_summary_ids(
                        connection,
                        int(row["id"]),
                        state,
                        sealed_only=True,
                    )
                )
                reason = ""
                if latest is None:
                    reason = "initial"
                else:
                    sources = connection.execute(
                        "SELECT summary_id, summary_updated_at"
                        " FROM tag_summary_sources WHERE version_id = ?",
                        (int(latest["id"]),),
                    ).fetchall()
                    source_ids = {int(item["summary_id"]) for item in sources}
                    current_updates: dict[int, str] = {}
                    if current_ids:
                        marks = ",".join("?" for _ in current_ids)
                        current_updates = {
                            int(item["id"]): str(item["updated_at"])
                            for item in connection.execute(
                                f"SELECT id, updated_at FROM summary_items"
                                f" WHERE id IN ({marks})",
                                tuple(sorted(current_ids)),
                            ).fetchall()
                        }
                    stale_sources = any(
                        current_updates.get(int(item["summary_id"]))
                        != str(item["summary_updated_at"])
                        for item in sources
                    )
                    if (
                        stale_sources
                        or (source_ids and source_ids - current_ids)
                        or (not source_ids and count < int(latest["source_count"]))
                    ):
                        reason = "rebuild"
                    elif count >= last_checked + TAG_SUMMARY_THRESHOLD:
                        reason = "increment"
                if not reason:
                    continue
                candidates.append(
                    {
                        "group_id": int(row["id"]),
                        "name": str(row["name"]),
                        "reason": reason,
                        "confirmed_count": count,
                        "last_checked_count": last_checked,
                    }
                )
        return candidates

    def clear_previews(self) -> list[date]:
        """Delete unsealed preview summaries and return their day list."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT date FROM entries"
                " WHERE has_content = 1 AND state = 'open'"
                " ORDER BY date"
            ).fetchall()
            days = [date.fromisoformat(str(row["date"])) for row in rows]
            connection.execute(
                "DELETE FROM summary_items"
                " WHERE entry_date IN ("
                "   SELECT date FROM entries WHERE state = 'open'"
                " )"
            )
        self.prune_unused_pending_tags()
        return days

    def prune_unused_pending_tags(self) -> int:
        """Delete pending logical tags that are no longer attached anywhere."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT g.id FROM tag_groups g"
                " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                " JOIN tag_group_members pm ON pm.tag_id = pt.id"
                "   AND pm.group_id = g.id AND pm.left_at IS NULL"
                " WHERE NOT EXISTS ("
                "   SELECT 1 FROM summary_tags st"
                "   JOIN tag_group_members m ON m.tag_id = st.tag_id"
                "     AND m.group_id = g.id AND m.left_at IS NULL"
                " )"
                " AND NOT EXISTS ("
                "   SELECT 1 FROM tag_group_members m2"
                "   JOIN tags t2 ON t2.id = m2.tag_id"
                "   WHERE m2.group_id = g.id AND m2.left_at IS NULL"
                "     AND t2.state = 'confirmed'"
                " )"
            ).fetchall()
            group_ids = [int(row["id"]) for row in rows]
        removed = 0
        for group_id in group_ids:
            try:
                self.delete_tag(group_id)
            except DiaryInvariantError:
                continue
            removed += 1
        return removed

    def generation_candidates(self) -> list[date]:
        """Return non-empty days that still lack a summary or a tag."""

        self.ensure_ready()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT e.date FROM entries e"
                " WHERE e.has_content = 1 AND e.state = 'sealed' AND ("
                "   NOT EXISTS (SELECT 1 FROM summary_items si"
                "               WHERE si.entry_date = e.date)"
                "   OR EXISTS (SELECT 1 FROM summary_items si"
                "              WHERE si.entry_date = e.date AND ("
                "                TRIM(si.body) = ''"
                "                OR NOT EXISTS (SELECT 1 FROM summary_tags st"
                "                               WHERE st.summary_id = si.id)"
                "              ))"
                " )"
                " ORDER BY e.date DESC"
            ).fetchall()
        return [date.fromisoformat(str(row["date"])) for row in rows]

    def search(
        self, query: object, *, include_unused: bool = False
    ) -> dict[str, object]:
        """Search tags, summaries and diary text as separate result sets."""

        self.ensure_ready()
        text = str(query).strip()
        if not text:
            raise DiaryValidationError("搜索词不能为空")
        needle = text.casefold()
        with self._connect() as connection:
            group_rows = connection.execute(
                "SELECT g.id FROM tag_groups g"
                " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                " JOIN tag_group_members pm ON pm.tag_id = pt.id"
                "   AND pm.group_id = g.id AND pm.left_at IS NULL"
                " WHERE EXISTS (SELECT 1 FROM tag_group_members m"
                "               WHERE m.group_id = g.id AND m.left_at IS NULL)"
                " ORDER BY g.name COLLATE NOCASE"
            ).fetchall()
            tag_results: list[dict[str, object]] = []
            for group_row in group_rows:
                group_id = int(group_row["id"])
                payload = self._tag_group_payload(connection, group_id)
                if payload is None:
                    continue
                if not include_unused and not bool(payload.get("in_use")):
                    continue
                name_score = 0.0
                name_match = False
                members = payload["members"]
                if isinstance(members, list):
                    for member in members:
                        if not isinstance(member, dict):
                            continue
                        member_name = str(member.get("name", ""))
                        lowered = member_name.casefold()
                        if lowered == needle:
                            score = 60.0
                        elif lowered.startswith(needle):
                            score = 40.0
                        elif needle in lowered:
                            score = 25.0
                        else:
                            score = 0.0
                        if not score:
                            continue
                        name_match = True
                        if not bool(member.get("is_primary")):
                            score -= 5.0
                        name_score = max(name_score, score)
                version_rows = connection.execute(
                    "SELECT id, body FROM tag_summary_versions"
                    " WHERE group_id = ? ORDER BY id DESC",
                    (group_id,),
                ).fetchall()
                version_score = 0.0
                version_match = False
                matched_version_id: int | None = None
                for row in version_rows:
                    hits = str(row["body"]).casefold().count(needle)
                    if not hits:
                        continue
                    version_match = True
                    score = 20.0 + min(hits, 5) * 2.0
                    if score > version_score:
                        version_score = score
                        matched_version_id = int(row["id"])
                if not name_match and not version_match:
                    continue
                result = dict(payload)
                result["match"] = {
                    "score": name_score + version_score,
                    "name": name_match,
                    "summary": version_match,
                    "summary_version_id": matched_version_id,
                    "query": text,
                }
                tag_results.append(result)
            tag_results.sort(
                key=lambda item: (
                    -float(dict(item["match"])["score"]),
                    str(item["name"]).casefold(),
                )
            )

            summary_rows = connection.execute(
                "SELECT * FROM summary_items ORDER BY entry_date DESC, id ASC"
            ).fetchall()
            raw_rows = connection.execute(
                "SELECT date, text FROM entries"
            ).fetchall()
            raw_text_by_day = {
                str(row["date"]): str(row["text"] or "") for row in raw_rows
            }
            summaries_by_day: dict[str, list[sqlite3.Row]] = {}
            for row in summary_rows:
                summaries_by_day.setdefault(str(row["entry_date"]), []).append(
                    row
                )
            summary_results: list[dict[str, object]] = []
            day_keys = sorted(
                set(raw_text_by_day) | set(summaries_by_day), reverse=True
            )
            for day_key in day_keys:
                day_summaries = summaries_by_day.get(day_key, [])
                raw_text = raw_text_by_day.get(day_key)
                raw_hits = 0 if raw_text is None else raw_text.casefold().count(needle)
                body_matches: list[tuple[sqlite3.Row, int]] = []
                for row in day_summaries:
                    body_hits = str(row["body"]).casefold().count(needle)
                    if body_hits:
                        body_matches.append((row, body_hits))
                if day_summaries:
                    for row, body_hits in body_matches:
                        payload_item = self._summary_payload(
                            row,
                            self._summary_tag_rows(connection, int(row["id"])),
                        )
                        payload_item["match"] = {
                            "score": 3.0
                            + min(body_hits, 10) * 0.25
                            + (
                                1.0 + min(raw_hits, 10) * 0.25
                                if raw_hits
                                else 0.0
                            ),
                            "summary": True,
                            "source": bool(raw_hits),
                            "summary_hits": body_hits,
                            "source_hits": raw_hits,
                            "query": text,
                        }
                        summary_results.append(payload_item)
                    if raw_hits and not body_matches:
                        chosen = max(
                            day_summaries,
                            key=lambda row: (
                                str(row["updated_at"]),
                                int(row["id"]),
                            ),
                        )
                        payload_item = self._summary_payload(
                            chosen,
                            self._summary_tag_rows(
                                connection, int(chosen["id"])
                            ),
                        )
                        payload_item["match"] = {
                            "score": 1.0
                            + min(raw_hits, 10) * 0.5,
                            "summary": False,
                            "source": True,
                            "summary_hits": 0,
                            "source_hits": raw_hits,
                            "query": text,
                        }
                        summary_results.append(payload_item)
                elif raw_hits:
                    summary_results.append(
                        {
                            "id": None,
                            "day": date.fromisoformat(day_key),
                            "kind": "source",
                            "body": "",
                            "state": "none",
                            "source": "source-only",
                            "created_at": "",
                            "updated_at": "",
                            "tags": [],
                            "match": {
                                "score": 1.0
                                + min(raw_hits, 10) * 0.5,
                                "summary": False,
                                "source": True,
                                "summary_hits": 0,
                                "source_hits": raw_hits,
                                "query": text,
                            },
                        }
                    )
            summary_results.sort(
                key=lambda item: (
                    -float(dict(item["match"])["score"]),
                    -date.fromisoformat(str(item["day"])).toordinal(),
                    -1 if item["id"] is None else int(item["id"]),
                )
            )
        return {
            "query": text,
            "tags": tag_results,
            "summaries": summary_results,
        }

    def pending_payload(self) -> dict[str, object]:
        """Return pending summary items, tag groups and tag links."""

        self.ensure_ready()
        with self._connect() as connection:
            summary_rows = connection.execute(
                "SELECT * FROM summary_items WHERE state = 'pending'"
                " ORDER BY entry_date DESC, id ASC"
            ).fetchall()
            summaries = [
                self._summary_payload(
                    row, self._summary_tag_rows(connection, int(row["id"]))
                )
                for row in summary_rows
            ]
            tag_rows = connection.execute(
                "SELECT g.id FROM tag_groups g"
                " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                " JOIN tag_group_members pm ON pm.tag_id = pt.id"
                "   AND pm.group_id = g.id AND pm.left_at IS NULL"
                " WHERE pt.state = 'pending'"
                "   AND EXISTS (SELECT 1 FROM tag_group_members m"
                "               WHERE m.group_id = g.id AND m.left_at IS NULL)"
                " ORDER BY g.name COLLATE NOCASE"
            ).fetchall()
            tags = [
                payload
                for row in tag_rows
                if (
                    payload := self._tag_group_payload(
                        connection, int(row["id"])
                    )
                )
                is not None
                and bool(payload.get("in_use"))
            ]
            link_rows = connection.execute(
                "SELECT st.summary_id, st.tag_id, st.state AS link_state,"
                " st.source, st.created_at,"
                " si.entry_date, si.kind, si.body AS summary_body,"
                " si.state AS summary_state,"
                " g.id AS group_id, g.name AS group_name,"
                " pt.id AS primary_tag_id, pt.state AS tag_state,"
                " t.name AS tag_name"
                " FROM summary_tags st"
                " JOIN summary_items si ON si.id = st.summary_id"
                " JOIN tags t ON t.id = st.tag_id"
                " JOIN tag_group_members m ON m.tag_id = t.id"
                "   AND m.left_at IS NULL"
                " JOIN tag_groups g ON g.id = m.group_id"
                " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                " JOIN tag_group_members pm ON pm.tag_id = pt.id"
                "   AND pm.group_id = g.id AND pm.left_at IS NULL"
                " WHERE st.state = 'pending'"
                " ORDER BY si.entry_date DESC, si.id ASC, g.name COLLATE NOCASE"
            ).fetchall()
            grouped_links: dict[tuple[int, int], list[sqlite3.Row]] = {}
            for row in link_rows:
                key = (int(row["summary_id"]), int(row["group_id"]))
                grouped_links.setdefault(key, []).append(row)
            links: list[dict[str, object]] = []
            for (summary_id, group_id), group_rows in grouped_links.items():
                chosen = next(
                    (
                        row
                        for row in group_rows
                        if int(row["tag_id"]) == int(row["primary_tag_id"])
                    ),
                    group_rows[0],
                )
                links.append(
                    {
                        "summary_id": summary_id,
                        "day": date.fromisoformat(str(chosen["entry_date"])),
                        "summary_kind": str(chosen["kind"]),
                        "summary_body": str(chosen["summary_body"]),
                        "summary_state": str(chosen["summary_state"]),
                        "group_id": group_id,
                        "group_name": str(chosen["group_name"]),
                        "tag_id": int(chosen["tag_id"]),
                        "tag_name": str(chosen["tag_name"]),
                        "primary_tag_id": int(chosen["primary_tag_id"]),
                        "tag_state": str(chosen["tag_state"]),
                        "link_state": "pending",
                        "source": str(chosen["source"]),
                        "created_at": str(chosen["created_at"]),
                    }
                )
        return {
            "summaries": summaries,
            "tags": [tag for tag in tags if tag is not None],
            "links": links,
        }

    def pending_counts(self) -> dict[str, int]:
        """Count the three pending layers independently."""

        self.ensure_ready()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT"
                " (SELECT COUNT(*) FROM summary_items"
                "  WHERE state = 'pending') AS summaries,"
                " (SELECT COUNT(*) FROM tag_groups g"
                "  JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                "  JOIN tag_group_members pm ON pm.tag_id = pt.id"
                "    AND pm.group_id = g.id AND pm.left_at IS NULL"
                "  WHERE pt.state = 'pending'"
                "    AND EXISTS (SELECT 1 FROM tag_group_members m"
                "                WHERE m.group_id = g.id"
                "                  AND m.left_at IS NULL)"
                "    AND EXISTS (SELECT 1 FROM summary_tags st"
                "                JOIN tag_group_members lm"
                "                  ON lm.tag_id = st.tag_id"
                "                 AND lm.group_id = g.id"
                "                 AND lm.left_at IS NULL)) AS tags,"
                " (SELECT COUNT(DISTINCT st.summary_id || ':' || m.group_id)"
                "  FROM summary_tags st"
                "  JOIN tag_group_members m ON m.tag_id = st.tag_id"
                "    AND m.left_at IS NULL"
                "  WHERE st.state = 'pending') AS links"
            ).fetchone()
            summaries = int(row["summaries"])
            tags = int(row["tags"])
            links = int(row["links"])
        return {
            "summaries": summaries,
            "tags": tags,
            "links": links,
            "total": summaries + tags + links,
        }

    def pending_count(self) -> int:
        """Count the pending summary, tag and tag-link decisions."""

        return int(self.pending_counts()["total"])

    def confirm_summary(self, summary_id: int) -> None:
        self.set_summary_state(summary_id, "confirmed")

    def confirm_link(self, summary_id: int, tag: object) -> int:
        return self.set_summary_tag_state(summary_id, tag, "confirmed")

    def confirm_tag(self, group_id: int) -> None:
        self.set_tag_state(group_id, "confirmed")

    def confirm_day(self, day: date) -> dict[str, int]:
        """Confirm all pending summaries, links and tags of *day*."""

        self.ensure_ready()
        now = _now()
        with self._connect() as connection:
            entry = connection.execute(
                "SELECT date, state FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
            if entry is None:
                raise KeyError(day)
            if str(entry["state"]) != "sealed":
                raise DiarySealedError(
                    f"{day.isoformat()} 尚未封存，AI 整理仅供预览"
                )
            summary_rows = connection.execute(
                "SELECT id FROM summary_items WHERE entry_date = ?",
                (day.isoformat(),),
            ).fetchall()
            if not summary_rows:
                return {"summaries": 0, "links": 0, "tags": 0}
            summary_ids = [int(row["id"]) for row in summary_rows]
            marks = ",".join("?" for _ in summary_ids)
            group_rows = connection.execute(
                "SELECT DISTINCT g.id AS group_id, pt.id AS primary_tag_id,"
                " pt.state AS tag_state"
                " FROM summary_tags st"
                " JOIN tags t ON t.id = st.tag_id"
                " JOIN tag_group_members m ON m.tag_id = t.id"
                "   AND m.left_at IS NULL"
                " JOIN tag_groups g ON g.id = m.group_id"
                " JOIN tags pt ON pt.name = g.name COLLATE NOCASE"
                " JOIN tag_group_members pm ON pm.tag_id = pt.id"
                "   AND pm.group_id = g.id AND pm.left_at IS NULL"
                f" WHERE st.summary_id IN ({marks})",
                summary_ids,
            ).fetchall()
            summary_count = connection.execute(
                "UPDATE summary_items SET state = 'confirmed', updated_at = ?"
                " WHERE entry_date = ? AND state = 'pending'",
                (now, day.isoformat()),
            ).rowcount
            link_count = connection.execute(
                "UPDATE summary_tags SET state = 'confirmed'"
                f" WHERE state = 'pending' AND summary_id IN ({marks})",
                summary_ids,
            ).rowcount
            tag_count = 0
            for row in group_rows:
                if str(row["tag_state"]) == "confirmed":
                    continue
                group_id = int(row["group_id"])
                connection.execute(
                    "UPDATE tags SET state = 'confirmed' WHERE id = ?",
                    (int(row["primary_tag_id"]),),
                )
                connection.execute(
                    "UPDATE tag_groups SET updated_at = ? WHERE id = ?",
                    (now, group_id),
                )
                tag_count += 1
        return {
            "summaries": int(summary_count),
            "links": int(link_count),
            "tags": tag_count,
        }

    def summary_for(self, day: date) -> tuple[str, str] | None:
        """Compatibility view of the first summary item of *day*."""

        self.ensure_ready()
        with self._connect() as connection:
            entry = connection.execute(
                "SELECT 1 FROM entries WHERE date = ?", (day.isoformat(),)
            ).fetchone()
            if entry is None:
                return None
            row = connection.execute(
                "SELECT body, state FROM summary_items"
                " WHERE entry_date = ? ORDER BY id ASC LIMIT 1",
                (day.isoformat(),),
            ).fetchone()
        if row is None:
            return ("", "none")
        return (str(row["body"]), str(row["state"]))

    def pending_entries(self) -> list[dict[str, object]]:
        """Compatibility queue used by the legacy single-summary views."""

        self.ensure_ready()
        payload = self.pending_payload()
        records: dict[date, dict[str, object]] = {}
        for summary in payload["summaries"]:
            assert isinstance(summary, dict)
            day = summary["day"]
            assert isinstance(day, date)
            record = records.setdefault(
                day,
                {
                    "day": day,
                    "text": "",
                    "summary": "",
                    "summary_state": "pending",
                    "tags": [],
                },
            )
            record["summaries"] = [
                *list(record.get("summaries", [])),
                summary,
            ]
            if not str(record["summary"]).strip():
                record["summary"] = str(summary["body"])
        for link in payload["links"]:
            assert isinstance(link, dict)
            day = link["day"]
            assert isinstance(day, date)
            record = records.setdefault(
                day,
                {
                    "day": day,
                    "text": "",
                    "summary": "",
                    "summary_state": "confirmed",
                    "tags": [],
                },
            )
            tags = record["tags"]
            assert isinstance(tags, list)
            if any(
                isinstance(tag, dict)
                and int(tag.get("tag_id", -1)) == int(link["group_id"])
                for tag in tags
            ):
                continue
            tags.append(
                {
                    "tag_id": int(link["group_id"]),
                    "name": str(link["group_name"]),
                    "similarity": None,
                    "source": str(link["source"]),
                }
            )
        result = list(records.values())
        for record in result:
            day = record["day"]
            assert isinstance(day, date)
            record["text"] = self.text_for(day) or ""
        result.sort(key=lambda record: record["day"], reverse=True)  # type: ignore[return-value]
        return result

    def seal_due(self, today: date) -> int:
        """Seal non-empty entries older than yesterday; discard empty ones."""

        self.ensure_ready()
        cutoff = (today - timedelta(days=1)).isoformat()
        now = _now()
        discarded: list[date] = []
        with self._connect() as connection:
            empty_rows = connection.execute(
                "SELECT date FROM entries WHERE has_content = 0 AND date < ?",
                (cutoff,),
            ).fetchall()
            discarded = [
                date.fromisoformat(str(row["date"])) for row in empty_rows
            ]
            if discarded:
                connection.execute(
                    "DELETE FROM entries WHERE has_content = 0 AND date < ?",
                    (cutoff,),
                )
            cursor = connection.execute(
                "UPDATE entries"
                " SET state = 'sealed', sealed_at = COALESCE(sealed_at, ?), updated_at = ?"
                " WHERE state = 'open' AND date < ?",
                (now, now, cutoff),
            )
            sealed = int(cursor.rowcount)
        for day in discarded:
            self._remove_cache_file(day)
        return sealed

    def seal(self, day: date) -> bool:
        """Seal *day*; discard it instead when it has no content."""

        self.ensure_ready()
        now = _now()
        discarded = False
        sealed = False
        with self._connect() as connection:
            row = connection.execute(
                "SELECT state, has_content FROM entries WHERE date = ?",
                (day.isoformat(),),
            ).fetchone()
            if row is None:
                raise KeyError(day)
            if str(row["state"]) != "open":
                return False
            if not bool(row["has_content"]):
                connection.execute(
                    "DELETE FROM entries WHERE date = ? AND has_content = 0",
                    (day.isoformat(),),
                )
                discarded = True
            else:
                connection.execute(
                    "UPDATE entries"
                    " SET state = 'sealed', sealed_at = COALESCE(sealed_at, ?), updated_at = ?"
                    " WHERE date = ? AND state = 'open'",
                    (now, now, day.isoformat()),
                )
                sealed = True
        if discarded:
            self._remove_cache_file(day)
        return sealed


__all__ = [
    "DB_NAME",
    "DiarySealedError",
    "DiaryStore",
    "default_home",
    "default_legacy_dir",
    "legacy_dirs",
]
