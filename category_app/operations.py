"""High-level write operations with their own transaction boundary.

The UI passes values and displays errors; it does not open a connection or
decide the order of writes.  Read-only lookups may still use ``db.connect``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from . import actions, db, multae, service, writes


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
