"""High-level write operations with their own transaction boundary.

The UI passes values and displays errors; it does not open a connection or
decide the order of writes.  Read-only lookups may still use ``db.connect``.
"""

from __future__ import annotations

import os
import shutil
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from . import (
    accounts,
    actions,
    backup,
    config,
    db,
    history,
    multae,
    semantic,
    service,
    text_edit,
    writes,
)


def _unique_ids(values: Iterable[int]) -> list[int]:
    result: list[int] = []
    for value in values:
        number = int(value)
        if number not in result:
            result.append(number)
    return result


def _tag_ids_for(
    conn, tag_ids: Iterable[int], tag_names: Iterable[str]
) -> list[int]:
    result = _unique_ids(tag_ids)
    for raw in tag_names:
        name = str(raw).strip()
        if not name:
            continue
        existing = actions.find_tag_by_name(conn, name)
        tag_id = int(existing["tag_id"]) if existing is not None else actions.create_tag(conn, name)
        if tag_id not in result:
            result.append(tag_id)
    return result


def register_file(
    *,
    root_key: str | Path,
    rel_path: str | Path,
    original_name: str | None = None,
    mime: str | None = None,
    sha256: str | None = None,
    tag_ids: Iterable[int] = (),
    tag_names: Iterable[str] = (),
) -> int:
    """Create one file record and its initial tag links in one transaction."""

    name = (original_name or Path(rel_path).name).strip()
    if not name:
        raise actions.ActionError("文件名为空")
    with writes.transaction() as conn:
        ids = _tag_ids_for(conn, tag_ids, tag_names)
        return actions.create_file_record(
            conn,
            root_key=root_key,
            rel_path=rel_path,
            original_name=name,
            mime=mime,
            sha256=sha256,
            tag_ids=ids,
        )


def copy_file_to_library(
    source: str | Path,
    *,
    destination_dir: str | Path | None = None,
    root_key: str | Path | None = None,
    register: Callable[..., int] = register_file,
) -> int:
    """Copy one external file into the default library and register it.

    The copy is staged under a hidden name and renamed into place before the
    database row is written.  If registration fails, both the staged copy and
    the final path are removed so the library never keeps an unregistered
    file from this action.
    """

    src = Path(source).expanduser()
    if not src.is_file():
        raise actions.ActionError(f"不是文件：{src}")
    target_dir = (
        Path(destination_dir).expanduser() if destination_dir else service.DEFAULT_DIR
    )
    root = Path(root_key).expanduser() if root_key else service.MANAGED_ROOT
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise actions.ActionError(f"无法创建默认文件库：{exc}") from exc
    destination = target_dir / src.name
    if destination.exists():
        raise actions.ActionError(f"默认文件库中已有同名文件：{destination}")
    try:
        rel_path = destination.relative_to(root)
    except ValueError as exc:
        raise actions.ActionError("默认文件库不在受管根内") from exc

    staged = target_dir / f".{src.name}.{uuid.uuid4().hex}.adding"
    placed = False
    try:
        shutil.copy2(src, staged)
        os.replace(staged, destination)
        placed = True
        return int(
            register(
                root_key=root,
                rel_path=rel_path,
                original_name=src.name,
                mime=actions.guess_mime(src.name),
            )
        )
    except Exception:
        try:
            staged.unlink(missing_ok=True)
        except OSError:
            pass
        if placed:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def register_tree(root: str | Path) -> dict[str, Any]:
    """Scan and register a directory tree in one transaction."""

    path = Path(root).expanduser()
    if not path.is_dir():
        raise actions.ActionError(f"不是目录：{path}")
    with writes.transaction() as conn:
        return actions.register_tree(conn, path)


def unregister_files(file_ids: Iterable[int]) -> None:
    ids = _unique_ids(file_ids)
    if not ids:
        return
    with writes.transaction() as conn:
        for file_id in ids:
            actions.unregister_file(conn, file_id)


def unregister_trees(targets: Iterable[tuple[str | Path, str | Path]]) -> list[int]:
    removed: list[int] = []
    items = list(targets)
    if not items:
        return removed
    with writes.transaction() as conn:
        for root, rel in items:
            removed.extend(actions.unregister_tree_records(conn, root, rel))
    return removed


def delete_trees(targets: Iterable[tuple[str | Path, str | Path]]) -> list[int]:
    removed: list[int] = []
    items = list(targets)
    if not items:
        return removed
    with writes.transaction() as conn:
        for root, rel in items:
            removed.extend(actions.delete_tree_records(conn, root, rel))
    return removed


def move_tree(
    root_key: str | Path, old_rel: str | Path, new_rel: str | Path
) -> int:
    old = str(old_rel).strip().strip("/")
    new = str(new_rel).strip().strip("/")
    if not old or not new:
        raise actions.ActionError("目录路径为空")
    with writes.transaction() as conn:
        return actions.move_tree_records(conn, root_key, old, new)


def rename_tag(tag_id: int, name: str) -> None:
    cleaned = str(name).strip()
    if not cleaned:
        raise actions.ActionError("标签名不能为空")
    with writes.transaction() as conn:
        actions.rename_tag(conn, int(tag_id), cleaned)


def delete_tags(tag_ids: Iterable[int]) -> None:
    ids = _unique_ids(tag_ids)
    if not ids:
        return
    with writes.transaction() as conn:
        for tag_id in ids:
            actions.delete_tag(conn, tag_id)

def convert_file(
    *,
    old_file_id: int | None,
    source: str | Path,
    target: str | Path,
    root_key: str | Path,
    rel_path: str | Path,
    original_name: str,
    text: str,
    keep_original: bool,
) -> int:
    """Convert one text file into .multae and move its relations atomically."""
    source_path = Path(source)
    target_path = Path(target)
    name = str(original_name).strip()
    if not name:
        raise actions.ActionError("文件名为空")
    try:
        multae.write_v1_document(target_path, text, [], allow_empty=True)
        with writes.transaction() as conn:
            tag_ids: list[int] = []
            old = service.file_page(conn, int(old_file_id)) if old_file_id else None
            if old:
                tag_ids = [int(item["tag_id"]) for item in old["tags"]]
            new_id = actions.create_file_record(
                conn,
                root_key=root_key,
                rel_path=rel_path,
                original_name=name,
                tag_ids=tag_ids,
            )
            if old_file_id and old and not keep_original:
                actions.copy_file_relations(conn, int(old_file_id), new_id)
                actions.unregister_file(conn, int(old_file_id))
                source_path.unlink()
            return new_id
    except Exception:
        target_path.unlink(missing_ok=True)
        raise



def virtual_move_node(
    root: int, node: int, parent: int, *, copy: bool = False
) -> int:
    """Move or copy one virtual-directory node under another tag."""

    with writes.transaction() as conn:
        if copy:
            return actions.virtual_copy_node(conn, int(root), int(node), int(parent))
        return actions.virtual_move_node(conn, int(root), int(node), int(parent))


def virtual_delete(root: int, start: int) -> int:
    with writes.transaction() as conn:
        return actions.virtual_delete(conn, int(root), int(start))


def virtual_extract(root: int, start: int) -> int:
    with writes.transaction() as conn:
        return actions.virtual_extract(conn, int(root), int(start))


def unhook_virtual(root: int, node: int) -> None:
    with writes.transaction() as conn:
        rows = db.rows(
            conn,
            "select src from category.tag_rel where dst = %s and rel = %s",
            (int(node), int(root)),
        )
        parents = {int(row["src"]) for row in rows}
        if len(parents) != 1:
            raise actions.ActionError("该虚目录有多个父目录，不能直接注销")
        actions.remove_tag_edge(conn, next(iter(parents)), int(node), int(root))


def add_virtual_child(root: int, parent: int, name: str) -> int:
    cleaned = str(name).strip()
    if not cleaned:
        raise actions.ActionError("标签名不能为空")
    with writes.transaction() as conn:
        tag = actions.find_tag_by_name(conn, cleaned)
        tag_id = int(tag["tag_id"]) if tag else actions.create_tag(conn, cleaned)
        actions.ensure_relation(conn, int(root))
        actions.add_tag_edge(conn, int(parent), int(tag_id), int(root))
        return tag_id


def move_file_tag(
    file_id: int, from_tag: int, to_tag: int, *, move: bool = True
) -> None:
    with writes.transaction() as conn:
        if move:
            actions.remove_tag_from_file(conn, int(file_id), int(from_tag))
        actions.add_tag_to_file(conn, int(file_id), int(to_tag))


def find_or_create_tag(
    name: str,
    *,
    info: str | None = None,
    transitive: bool = False,
    reflexive: bool = False,
    is_symmetric: bool = False,
) -> int:
    clean = name.strip()
    if not clean:
        raise actions.ActionError("标签名不能为空")
    with writes.transaction() as conn:
        existing = actions.find_tag_by_name(conn, clean)
        if existing is not None:
            return int(existing["tag_id"])
        if transitive or reflexive or is_symmetric:
            return actions.create_relation_tag(
                conn,
                clean,
                transitive=transitive,
                reflexive=reflexive,
                is_symmetric=is_symmetric,
                info=info,
            )
        return actions.create_tag(conn, clean, info)


def add_file_tag(file_id: int, tag_id: int) -> None:
    with writes.transaction() as conn:
        actions.add_tag_to_file(conn, int(file_id), int(tag_id))


def add_file_tag_named(file_id: int, name: str) -> tuple[int, bool]:
    """Attach a tag by name, creating it in the same transaction if needed."""

    clean = name.strip()
    if not clean:
        raise actions.ActionError("标签名不能为空")
    with writes.transaction() as conn:
        existing = actions.find_tag_by_name(conn, clean)
        created = existing is None
        tag_id = (
            int(existing["tag_id"])
            if existing is not None
            else actions.create_tag(conn, clean)
        )
        actions.add_tag_to_file(conn, int(file_id), tag_id)
        return tag_id, created


def remove_file_tag(file_id: int, tag_id: int) -> None:
    with writes.transaction() as conn:
        actions.remove_tag_from_file(conn, int(file_id), int(tag_id))


def ensure_relation(
    tag_id: int,
    *,
    transitive: bool = False,
    reflexive: bool = False,
    is_symmetric: bool = False,
) -> None:
    with writes.transaction() as conn:
        actions.ensure_relation(
            conn,
            int(tag_id),
            transitive=transitive,
            reflexive=reflexive,
            is_symmetric=is_symmetric,
        )


def clear_relations(
    *,
    file_ids: Iterable[int] = (),
    tag_ids: Iterable[int] = (),
) -> None:
    files = _unique_ids(file_ids)
    tags = _unique_ids(tag_ids)
    if not files and not tags:
        return
    with writes.transaction() as conn:
        for file_id in files:
            actions.clear_file_relations(conn, file_id)
        for tag_id in tags:
            actions.clear_tag_relations(conn, tag_id)


def add_file_relation(src: int, dst: int, rel: int) -> None:
    with writes.transaction() as conn:
        actions.ensure_relation(conn, int(rel))
        actions.add_file_edge(conn, int(src), int(dst), int(rel))


def add_tag_relation(src: int, dst: int, rel: int) -> None:
    with writes.transaction() as conn:
        actions.ensure_relation(conn, int(rel))
        actions.add_tag_edge(conn, int(src), int(dst), int(rel))


def create_note_file(
    source_id: int,
    *,
    root_key: str,
    rel_path: str,
    original_name: str,
    copy_tags: bool = True,
    copy_edges: bool = True,
    tag_id: int | None = None,
    relation_name: str = "note",
) -> int:
    """Register a generated note and optional copied tags/edges.

    The caller writes the document first; this function only owns the DB
    transaction so a failed registration can be rolled back as a unit.
    """
    with writes.transaction() as conn:
        src = service.file_page(conn, int(source_id))
        if src is None:
            raise ValueError("原文件记录已不存在")
        tag_ids: list[int] = []
        if copy_tags:
            tag_ids.extend(int(item["tag_id"]) for item in src["tags"])
        if tag_id is not None and int(tag_id) not in tag_ids:
            tag_ids.append(int(tag_id))
        note_id = actions.create_file_record(
            conn,
            root_key=root_key,
            rel_path=rel_path,
            original_name=original_name,
            tag_ids=tag_ids,
        )
        if copy_edges:
            actions.copy_file_relations(conn, int(source_id), note_id)
        rel = actions.find_tag_by_name(conn, relation_name)
        if rel is None:
            rel_id = actions.create_relation_tag(
                conn, relation_name, info="Notes 插件：note → 原文件"
            )
        else:
            rel_id = int(rel["tag_id"])
            actions.ensure_relation(conn, rel_id)
        actions.add_file_edge(conn, note_id, int(source_id), rel_id)
        return note_id


def remove_file_relation(src: int, dst: int, rel: int) -> None:
    with writes.transaction() as conn:
        actions.remove_file_edge(conn, int(src), int(dst), int(rel))


def remove_tag_relation(src: int, dst: int, rel: int) -> None:
    with writes.transaction() as conn:
        actions.remove_tag_edge(conn, int(src), int(dst), int(rel))


def rename_file(file_id: int, name: str) -> None:
    clean = name.strip()
    if not clean:
        raise actions.ActionError("文件名不能为空")
    with writes.transaction() as conn:
        actions.rename_file_record(conn, int(file_id), clean)


def rename_file_on_disk(file_id: int, name: str) -> Path:
    """Rename one registered file on disk and update its DB path atomically.

    The DB transaction is opened only after the filesystem move succeeds; if
    the transaction fails, the move is rolled back.  This is the entry point
    for UI surfaces that do not already perform a filesystem move themselves.
    """

    clean = name.strip()
    if not clean or clean in {".", ".."} or any(ch in clean for ch in ("/", "\\", "\x00")):
        raise actions.ActionError("文件名不合法")
    with db.connect() as conn:
        data = service.file_page(conn, int(file_id))
    if data is None:
        raise actions.ActionError("文件不存在")
    root = Path(data["file"]["root_key"]).expanduser().resolve()
    old_path = (root / data["file"]["rel_path"]).expanduser().resolve()
    new_path = old_path.with_name(clean)
    if new_path == old_path:
        return old_path
    if new_path.exists():
        raise actions.ActionError(f"已存在同名文件：{new_path.name}")
    if not old_path.exists():
        raise actions.ActionError(f"原文件不存在：{old_path}")
    try:
        relative = new_path.relative_to(root)
    except ValueError as exc:
        raise actions.ActionError("新文件名不在原根目录下") from exc
    try:
        old_path.rename(new_path)
    except OSError as exc:
        raise actions.ActionError(f"移动磁盘文件失败：{exc}") from exc
    try:
        with writes.transaction() as conn:
            actions.rename_file_record(conn, int(file_id), clean)
            actions.update_file_path(conn, int(file_id), root_key=root, rel_path=relative)
    except Exception:
        try:
            new_path.rename(old_path)
        except OSError:
            pass
        raise
    return new_path


def update_tag_info(tag_id: int, info: str | None) -> None:
    with writes.transaction() as conn:
        actions.update_tag_info(conn, int(tag_id), info)


def move_file(
    file_id: int,
    *,
    new_name: str,
    root_key: str | Path,
    rel_path: str | Path,
) -> None:
    clean = new_name.strip()
    if not clean:
        raise actions.ActionError("文件名不能为空")
    with writes.transaction() as conn:
        actions.rename_file_record(conn, int(file_id), clean)
        actions.update_file_path(conn, int(file_id), root_key=root_key, rel_path=rel_path)


def relocate_directory(
    *,
    old_root: str | Path,
    old_rel: str,
    new_root: str | Path,
    new_rel: str,
) -> int:
    """Rewrite the managed paths under one directory after a filesystem move."""
    source = str(old_root)
    target_root = str(new_root)
    prefix = old_rel.rstrip("/")
    moved = 0
    with writes.transaction() as conn:
        rows = db.rows(
            conn,
            "select file_id, rel_path from category.file where root_key = %s",
            (source,),
        )
        for row in rows:
            rel = str(row["rel_path"])
            if rel != prefix and not rel.startswith(prefix + "/"):
                continue
            suffix = rel[len(prefix):].lstrip("/")
            new_path = f"{new_rel}/{suffix}" if suffix else new_rel
            actions.update_file_path(
                conn,
                int(row["file_id"]),
                root_key=target_root,
                rel_path=new_path,
            )
            moved += 1
    return moved


#: Library tables cleared by ``clear_library``.  ``schema_migrations`` and
#: configuration data deliberately stay behind.
_LIBRARY_TABLES = (
    "category.file",
    "category.tag",
    "category.relation",
    "category.file_tag",
    "category.file_rel",
    "category.tag_rel",
    "category.file_map",
    "category.tag_map",
)

_CLEAR_LOCK = threading.Lock()


@dataclass(frozen=True)
class ClearResult:
    """What a successful ``clear_library`` removed."""

    safety_backup: Path
    files: int
    tags: int
    relations: int


class ClearLibraryError(RuntimeError):
    """The database was cleared, but one of the on-disk roots could not be."""

    def __init__(self, message: str, *, result: ClearResult) -> None:
        super().__init__(message)
        self.result = result


def _empty_directory(root: Path, *, keep: Iterable[str] = ()) -> None:
    """Remove every child of *root*, preserving ``keep`` entries."""
    root.mkdir(parents=True, exist_ok=True)
    kept = set(keep)
    for entry in root.iterdir():
        if entry.name in kept:
            continue
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def clear_library(
    *,
    backup_parent: str | Path | None = None,
    pg_dump_runner: Callable[[str, Path], None] | None = None,
    managed_root: str | Path | None = None,
    history_root: str | Path | None = None,
    vectors_root: str | Path | None = None,
) -> ClearResult:
    """Back up, then empty the current library and its derived roots.

    The safety backup is created *before* the transaction.  If it fails, no
    database row or file is touched.  ``file/default/`` is a reserved managed
    directory and is preserved so new unfiled files still have a home.
    """
    parent = Path(backup_parent).expanduser() if backup_parent else Path.home() / "category-backups"
    managed = Path(managed_root).expanduser() if managed_root else service.MANAGED_ROOT
    hist = Path(history_root).expanduser() if history_root else history.history_root()
    vectors = Path(vectors_root).expanduser() if vectors_root else semantic.vectors_root()

    with _CLEAR_LOCK:
        snapshot = backup.create_backup(
            parent,
            pg_dump_runner=pg_dump_runner,
            managed_root=managed,
            history_root=hist,
            vectors_root=vectors,
        )
        with writes.transaction() as conn:
            counts = service.library_counts(conn)
            conn.execute(
                "truncate " + ", ".join(_LIBRARY_TABLES) + " restart identity cascade"
            )

        result = ClearResult(
            safety_backup=Path(snapshot.path),
            files=counts.get("files", 0),
            tags=counts.get("tags", 0),
            relations=counts.get("relations", 0),
        )
        try:
            _empty_directory(managed, keep={"default"})
            _empty_directory(managed / "default")
            _empty_directory(hist)
            _empty_directory(vectors)
        except OSError as exc:
            raise ClearLibraryError(
                f"数据库已清空，但清理文件目录失败：{exc}", result=result
            ) from exc
        return result


@dataclass(frozen=True)
class RenumberResult:
    """How many rows were compacted by :func:`renumber_ids`."""

    files: int
    tags: int
    safety_backup: Path | None = None


_RENUMBER_LOCK = threading.Lock()


def _reset_identity(conn, table: str, column: str) -> None:
    sequence = db.scalar(
        conn,
        "select pg_get_serial_sequence(%s, %s)",
        (table, column),
    )
    if not sequence:
        return
    maximum = db.scalar(
        conn,
        f"select coalesce(max({column}), 0) from {table}",
    )
    maximum = int(maximum or 0)
    conn.execute(
        "select setval(%s::regclass, %s, %s)",
        (sequence, max(maximum, 1), maximum > 0),
    )


# Two-phase updates keep every foreign key valid after each statement.  The
# first phase moves ids beyond the current range; the second renumbers them by
# their old order.  All tables that reference a file/tag id are updated in the
# same statement as the identity column, so PostgreSQL's immediate FK checks
# only see the final mapping.
_FILE_TEMP_SQL = """
WITH mapping AS (
    SELECT file_id AS old_id, file_id + %s AS temp_id
    FROM category.file
),
u_file AS (
    UPDATE category.file f
    SET file_id = m.temp_id
    FROM mapping m
    WHERE f.file_id = m.old_id
),
u_file_tag AS (
    UPDATE category.file_tag x
    SET file_id = m.temp_id
    FROM mapping m
    WHERE x.file_id = m.old_id
),
u_file_rel AS (
    UPDATE category.file_rel x
    SET src = ms.temp_id, dst = md.temp_id
    FROM mapping ms, mapping md
    WHERE x.src = ms.old_id AND x.dst = md.old_id
),
u_file_map AS (
    UPDATE category.file_map x
    SET file_id = m.temp_id
    FROM mapping m
    WHERE x.file_id = m.old_id
),
u_file_acl AS (
    UPDATE category.file_acl x
    SET file_id = m.temp_id
    FROM mapping m
    WHERE x.file_id = m.old_id
)
SELECT 1
"""

_FILE_COMPACT_SQL = """
WITH mapping AS (
    SELECT file_id AS temp_id,
           row_number() OVER (ORDER BY file_id) AS new_id
    FROM category.file
),
u_file AS (
    UPDATE category.file f
    SET file_id = m.new_id
    FROM mapping m
    WHERE f.file_id = m.temp_id
),
u_file_tag AS (
    UPDATE category.file_tag x
    SET file_id = m.new_id
    FROM mapping m
    WHERE x.file_id = m.temp_id
),
u_file_rel AS (
    UPDATE category.file_rel x
    SET src = ms.new_id, dst = md.new_id
    FROM mapping ms, mapping md
    WHERE x.src = ms.temp_id AND x.dst = md.temp_id
),
u_file_map AS (
    UPDATE category.file_map x
    SET file_id = m.new_id
    FROM mapping m
    WHERE x.file_id = m.temp_id
),
u_file_acl AS (
    UPDATE category.file_acl x
    SET file_id = m.new_id
    FROM mapping m
    WHERE x.file_id = m.temp_id
)
SELECT 1
"""

_TAG_TEMP_SQL = """
WITH mapping AS (
    SELECT tag_id AS old_id, tag_id + %s AS temp_id
    FROM category.tag
),
u_tag AS (
    UPDATE category.tag t
    SET tag_id = m.temp_id
    FROM mapping m
    WHERE t.tag_id = m.old_id
),
u_relation AS (
    UPDATE category.relation x
    SET tag_id = m.temp_id
    FROM mapping m
    WHERE x.tag_id = m.old_id
),
u_file_tag AS (
    UPDATE category.file_tag x
    SET tag_id = m.temp_id
    FROM mapping m
    WHERE x.tag_id = m.old_id
),
u_tag_rel AS (
    UPDATE category.tag_rel x
    SET src = ms.temp_id, dst = md.temp_id, rel = mr.temp_id
    FROM mapping ms, mapping md, mapping mr
    WHERE x.src = ms.old_id AND x.dst = md.old_id AND x.rel = mr.old_id
),
u_file_rel AS (
    UPDATE category.file_rel x
    SET rel = m.temp_id
    FROM mapping m
    WHERE x.rel = m.old_id
),
u_tag_map AS (
    UPDATE category.tag_map x
    SET tag_id = m.temp_id
    FROM mapping m
    WHERE x.tag_id = m.old_id
),
u_tag_acl AS (
    UPDATE category.tag_acl x
    SET tag_id = m.temp_id
    FROM mapping m
    WHERE x.tag_id = m.old_id
)
SELECT 1
"""

_TAG_COMPACT_SQL = """
WITH mapping AS (
    SELECT tag_id AS temp_id,
           row_number() OVER (ORDER BY tag_id) AS new_id
    FROM category.tag
),
u_tag AS (
    UPDATE category.tag t
    SET tag_id = m.new_id
    FROM mapping m
    WHERE t.tag_id = m.temp_id
),
u_relation AS (
    UPDATE category.relation x
    SET tag_id = m.new_id
    FROM mapping m
    WHERE x.tag_id = m.temp_id
),
u_file_tag AS (
    UPDATE category.file_tag x
    SET tag_id = m.new_id
    FROM mapping m
    WHERE x.tag_id = m.temp_id
),
u_tag_rel AS (
    UPDATE category.tag_rel x
    SET src = ms.new_id, dst = md.new_id, rel = mr.new_id
    FROM mapping ms, mapping md, mapping mr
    WHERE x.src = ms.temp_id AND x.dst = md.temp_id AND x.rel = mr.temp_id
),
u_file_rel AS (
    UPDATE category.file_rel x
    SET rel = m.new_id
    FROM mapping m
    WHERE x.rel = m.temp_id
),
u_tag_map AS (
    UPDATE category.tag_map x
    SET tag_id = m.new_id
    FROM mapping m
    WHERE x.tag_id = m.temp_id
),
u_tag_acl AS (
    UPDATE category.tag_acl x
    SET tag_id = m.new_id
    FROM mapping m
    WHERE x.tag_id = m.temp_id
)
SELECT 1
"""


def renumber_ids(
    *,
    backup_parent: str | Path | None = None,
    create_safety_backup: bool = True,
    pg_dump_runner: Callable[[str, Path], None] | None = None,
    managed_root: str | Path | None = None,
    history_root: str | Path | None = None,
    vectors_root: str | Path | None = None,
) -> RenumberResult:
    """Compact file and tag ids to consecutive values starting at 1.

    A safety backup is created before the transaction so a failed or unwanted
    renumber can be restored.  This intentionally invalidates
    ``{{category:<id>}}`` references: ids are the persisted identity those
    references point at.
    """
    with _RENUMBER_LOCK:
        snapshot: Path | None = None
        if create_safety_backup:
            parent = (
                Path(backup_parent).expanduser()
                if backup_parent
                else Path.home() / "category-backups"
            )
            snapshot = backup.create_backup(
                parent,
                pg_dump_runner=pg_dump_runner,
                managed_root=managed_root,
                history_root=history_root,
                vectors_root=vectors_root,
            ).path
        with writes.transaction() as conn:
            file_counts = db.one(
                conn,
                "select count(*)::int as n, coalesce(max(file_id), 0) as maximum "
                "from category.file",
            ) or {"n": 0, "maximum": 0}
            tag_counts = db.one(
                conn,
                "select count(*)::int as n, coalesce(max(tag_id), 0) as maximum "
                "from category.tag",
            ) or {"n": 0, "maximum": 0}
            files = int(file_counts["n"])
            tags = int(tag_counts["n"])
            maximum = max(int(file_counts["maximum"]), int(tag_counts["maximum"]))
            if maximum:
                offset = maximum + 1000
                if files:
                    conn.execute(_FILE_TEMP_SQL, (offset,))
                    conn.execute(_FILE_COMPACT_SQL)
                if tags:
                    conn.execute(_TAG_TEMP_SQL, (offset,))
                    conn.execute(_TAG_COMPACT_SQL)
                # graph_revision is a cache; clear it after renaming so stale
                # ids cannot collide with the new compact ids.
                conn.execute("delete from category.graph_revision")
            _reset_identity(conn, "category.file", "file_id")
            _reset_identity(conn, "category.tag", "tag_id")
            return RenumberResult(files=files, tags=tags, safety_backup=snapshot)


def create_owner_account(
    username: Any,
    password: Any,
    display_name: Any = "",
) -> dict[str, Any]:
    """Create the single library owner account."""

    with writes.transaction() as conn:
        return accounts.create_owner(conn, username, password, display_name)


def initialize_owner(
    username: Any,
    password: Any,
    display_name: Any = "",
) -> tuple[str, accounts.Viewer]:
    """Create the first owner and its first web session atomically."""

    with writes.transaction() as conn:
        if not accounts.setup_required(conn):
            raise accounts.ConflictError("已存在所有者账户")
        account = accounts.create_owner(conn, username, password, display_name)
        token = accounts.create_session(conn, int(account["account_id"]))
        viewer = accounts.viewer_for_account(conn, account)
        return token, viewer


def create_owner_session() -> tuple[str, accounts.Viewer] | None:
    """Create a web session for the existing owner, if setup is complete.

    The desktop shell runs on the local machine and already has full access to
    the library, so it can open the shared web UI without asking for the owner
    password again.  Browsers and the remote PWA still authenticate normally.
    """

    with writes.transaction() as conn:
        owner = accounts.get_owner(conn)
        if owner is None:
            return None
        token = accounts.create_session(conn, int(owner["account_id"]))
        viewer = accounts.viewer_for_account(conn, owner)
        return token, viewer


def create_reader_account(
    username: Any,
    password: Any,
    display_name: Any = "",
) -> dict[str, Any]:
    with writes.transaction() as conn:
        return accounts.create_account(conn, username, password, display_name)


def login_account(
    username: Any,
    password: Any,
) -> tuple[str, accounts.Viewer] | None:
    with writes.transaction() as conn:
        account = accounts.authenticate(conn, username, password)
        if account is None:
            return None
        token = accounts.create_session(conn, int(account["account_id"]))
        viewer = accounts.viewer_for_account(conn, account)
        return token, viewer


def logout_account(token: str | None) -> None:
    if not token:
        return
    with writes.transaction() as conn:
        accounts.delete_session(conn, token)


def create_account_group(
    group_name: Any,
    owner_account_id: Any,
    member_ids: Iterable[Any] = (),
) -> dict[str, Any]:
    with writes.transaction() as conn:
        return accounts.create_group(
            conn,
            group_name,
            owner_account_id,
            member_ids,
        )


def set_account_group_member(
    group_id: int,
    account_id: Any,
    present: bool,
) -> dict[str, Any]:
    with writes.transaction() as conn:
        return accounts.set_group_member(conn, group_id, account_id, present)


def update_file_acl(
    file_id: int,
    *,
    read_scope: Any,
    read_group_id: Any = None,
    download_scope: Any,
    download_group_id: Any = None,
    updated_by: Any = None,
) -> dict[str, Any]:
    with writes.transaction() as conn:
        return accounts.set_file_acl(
            conn,
            file_id,
            read_scope=read_scope,
            read_group_id=read_group_id,
            download_scope=download_scope,
            download_group_id=download_group_id,
            updated_by=updated_by,
        )


def update_tag_acl(
    tag_id: int,
    *,
    read_scope: Any,
    read_group_id: Any = None,
    updated_by: Any = None,
) -> dict[str, Any]:
    with writes.transaction() as conn:
        return accounts.set_tag_acl(
            conn,
            tag_id,
            read_scope=read_scope,
            read_group_id=read_group_id,
            updated_by=updated_by,
        )


def _file_edit_target(file_id: int) -> tuple[dict[str, Any], Path]:
    with db.connect() as conn:
        page = service.file_page(conn, file_id)
    if page is None:
        raise FileNotFoundError("未找到文件")
    row = page["file"]
    root_key = str(row.get("root_key") or "")
    rel_path = str(row.get("rel_path") or "")
    if not root_key or not rel_path:
        raise FileNotFoundError("文件路径不完整")
    path = Path(root_key) / rel_path
    if not path.is_file():
        raise FileNotFoundError("文件不存在或已被移动")
    if not text_edit.is_editable_text(row):
        raise text_edit.NotEditableError("此文件不支持在线编辑")
    return row, path


def _history_limits() -> tuple[int, int]:
    try:
        settings = config.Config()
        return (
            max(1, int(settings.history_max_versions)),
            max(1, int(settings.history_max_days)),
        )
    except Exception:
        return 10, 7


def read_text_edit(file_id: int) -> dict[str, Any]:
    """Load an editable text file and the revision of its on-disk bytes."""

    row, path = _file_edit_target(file_id)
    content, digest, size = text_edit.read_text(path)
    return {
        "file": row,
        "content": content,
        "sha256": digest,
        "size": size,
    }


def save_text_edit(
    file_id: int,
    content: Any,
    base_sha256: Any,
    *,
    max_versions: int | None = None,
    max_days: int | None = None,
) -> dict[str, Any]:
    """Save an edited text file without touching the database row."""

    if not isinstance(content, str):
        raise text_edit.TextValidationError("content 必须是字符串")
    if not isinstance(base_sha256, str):
        raise text_edit.TextValidationError("base_sha256 必须是 64 位十六进制字符串")
    base_sha256 = base_sha256.strip().lower()
    if len(base_sha256) != 64 or any(
        char not in "0123456789abcdef" for char in base_sha256
    ):
        raise text_edit.TextValidationError("base_sha256 必须是 64 位十六进制字符串")

    row, path = _file_edit_target(file_id)
    new_text = text_edit.normalize_newlines(content)
    if len(new_text.encode("utf-8")) > text_edit.MAX_TEXT_BYTES:
        raise text_edit.TextFileTooLargeError("文件超过 8 MB，暂不支持在线保存")
    current_text, current_sha, current_size = text_edit.read_text(path)
    if base_sha256 != current_sha:
        raise text_edit.TextConflictError("文件已被修改，请重新加载后再保存")
    self_refs = text_edit.self_reference_ids(new_text, file_id)
    if self_refs:
        raise text_edit.SelfReferenceError(self_refs)
    if new_text == current_text:
        return {
            "file": row,
            "sha256": current_sha,
            "size": current_size,
            "changed": False,
            "snapshot": False,
        }
    if max_versions is None or max_days is None:
        default_versions, default_days = _history_limits()
    else:
        default_versions = default_days = 1
    versions = default_versions if max_versions is None else max(1, int(max_versions))
    days = default_days if max_days is None else max(1, int(max_days))
    snapshot = False
    try:
        snapshot = history.HistoryStore().snapshot(
            path,
            current_text,
            max_versions=versions,
            max_days=days,
        )
    except Exception:
        snapshot = False
    digest, size = text_edit.write_text(path, new_text)
    return {
        "file": row,
        "sha256": digest,
        "size": size,
        "changed": True,
        "snapshot": snapshot,
    }
