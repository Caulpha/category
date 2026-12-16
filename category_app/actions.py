"""写操作：标签、文件登记、挂接、目录扫描与 Web 账户/权限。

所有函数都接收一个连接，事务由 ``writes.transaction()`` 打开；
这里不提交、不回滚，也不碰磁盘（磁盘动作在 UI 层做）。
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any, Iterable

import psycopg

from . import db


class ActionError(Exception):
    """可以直接展示给用户的业务错误。"""


def find_tag_by_name(conn: psycopg.Connection[Any], name: str) -> dict[str, Any] | None:
    return db.one(
        conn,
        "select tag_id, tag_name, tag_info from category.tag where lower(tag_name) = lower(%s) limit 1",
        (name,),
    )


def create_tag(
    conn: psycopg.Connection[Any],
    name: str,
    info: str | None = None,
) -> int:
    name = name.strip()
    if not name:
        raise ActionError("标签名不能为空")
    row = db.one(
        conn,
        "insert into category.tag (tag_name, tag_info) values (%s, %s) returning tag_id",
        (name, info or None),
    )
    assert row is not None
    return int(row["tag_id"])


def create_relation_tag(
    conn: psycopg.Connection[Any],
    name: str,
    *,
    transitive: bool = False,
    reflexive: bool = False,
    is_symmetric: bool = False,
    info: str | None = None,
) -> int:
    tag_id = create_tag(conn, name, info)
    db.rows(
        conn,
        """
        insert into category.relation (tag_id, transitive, reflexive, is_symmetric)
        values (%s, %s, %s, %s) returning tag_id
        """,
        (tag_id, transitive, reflexive, is_symmetric),
    )
    return tag_id


def add_tag_to_file(conn: psycopg.Connection[Any], file_id: int, tag_id: int) -> None:
    db.rows(
        conn,
        """
        insert into category.file_tag (file_id, tag_id) values (%s, %s)
        on conflict (file_id, tag_id) do nothing
        """,
        (file_id, tag_id),
    )


def remove_tag_from_file(conn: psycopg.Connection[Any], file_id: int, tag_id: int) -> None:
    db.rows(
        conn,
        "delete from category.file_tag where file_id = %s and tag_id = %s",
        (file_id, tag_id),
    )


def _name_taken(
    conn: psycopg.Connection[Any],
    name: str,
    exclude_file_id: int | None = None,
) -> bool:
    if exclude_file_id is None:
        sql = "select 1 from category.file where lower(original_name) = lower(%s) limit 1"
        params: tuple[Any, ...] = (name,)
    else:
        sql = (
            "select 1 from category.file "
            "where lower(original_name) = lower(%s) and file_id <> %s limit 1"
        )
        params = (name, exclude_file_id)
    return db.one(conn, sql, params) is not None


def create_file_record(
    conn: psycopg.Connection[Any],
    *,
    root_key: str | Path,
    rel_path: str | Path,
    original_name: str | None = None,
    mime: str | None = None,
    sha256: str | None = None,
    tag_ids: Iterable[int] = (),
) -> int:
    rel = Path(rel_path).as_posix()
    name = (original_name or Path(rel).name).strip()
    if not name:
        raise ActionError("文件名为空")
    if _name_taken(conn, name):
        raise ActionError(f"文件名「{name}」已被占用（文件全局不可重名）")
    row = db.one(
        conn,
        """
        insert into category.file (sha256, mime, root_key, rel_path, original_name)
        values (%s, %s, %s, %s, %s)
        returning file_id
        """,
        (sha256 or None, mime or guess_mime(name), str(root_key), rel, name),
    )
    assert row is not None
    file_id = int(row["file_id"])
    for tag_id in tag_ids:
        add_tag_to_file(conn, file_id, int(tag_id))
    return file_id


def unregister_file(conn: psycopg.Connection[Any], file_id: int) -> None:
    db.rows(conn, "delete from category.file where file_id = %s", (file_id,))


def copy_file_relations(
    conn: psycopg.Connection[Any], source_id: int, target_id: int
) -> None:
    """Copy file-to-file relation edges from one file to another."""
    db.rows(
        conn,
        """
        insert into category.file_rel (src, dst, rel)
        select %s, dst, rel from category.file_rel
        where src = %s and dst <> %s
        on conflict do nothing
        """,
        (target_id, source_id, target_id),
    )
    db.rows(
        conn,
        """
        insert into category.file_rel (src, dst, rel)
        select src, %s, rel from category.file_rel
        where dst = %s and src <> %s
        on conflict do nothing
        """,
        (target_id, source_id, target_id),
    )


def delete_tag(conn: psycopg.Connection[Any], tag_id: int) -> None:
    """Delete a tag entity; links and relation edges cascade in the database."""
    db.rows(conn, "delete from category.tag where tag_id = %s", (tag_id,))


def clear_file_relations(conn: psycopg.Connection[Any], file_id: int) -> None:
    """Remove every tag link attached to a file, leaving the file entity intact."""
    db.rows(conn, "delete from category.file_tag where file_id = %s", (file_id,))


def clear_tag_relations(conn: psycopg.Connection[Any], tag_id: int) -> None:
    """Remove every file link and graph edge touching a tag, keeping the tag."""
    db.rows(conn, "delete from category.file_tag where tag_id = %s", (tag_id,))
    db.rows(
        conn,
        "delete from category.tag_rel where src = %s or dst = %s",
        (tag_id, tag_id),
    )


def remove_tag_edge(
    conn: psycopg.Connection[Any], src: int, dst: int, rel: int
) -> None:
    """Detach one parent -> child edge from a virtual directory graph."""
    db.rows(
        conn,
        "delete from category.tag_rel where src = %s and dst = %s and rel = %s",
        (src, dst, rel),
    )


def remove_file_edge(
    conn: psycopg.Connection[Any], src: int, dst: int, rel: int
) -> None:
    """Detach one file -> file relation edge."""
    db.rows(
        conn,
        "delete from category.file_rel where src = %s and dst = %s and rel = %s",
        (src, dst, rel),
    )


def rename_file_record(
    conn: psycopg.Connection[Any],
    file_id: int,
    new_name: str,
) -> None:
    name = new_name.strip()
    if not name:
        raise ActionError("文件名不能为空")
    if _name_taken(conn, name, exclude_file_id=file_id):
        raise ActionError(f"文件名「{name}」已被占用（文件全局不可重名）")
    db.rows(
        conn,
        "update category.file set original_name = %s where file_id = %s",
        (name, file_id),
    )


def rename_tag(conn: psycopg.Connection[Any], tag_id: int, new_name: str) -> None:
    name = new_name.strip()
    if not name:
        raise ActionError("标签名不能为空")
    db.rows(conn, "update category.tag set tag_name = %s where tag_id = %s", (name, tag_id))


def update_tag_info(conn: psycopg.Connection[Any], tag_id: int, info: str | None) -> None:
    cleaned = (info or "").strip() or None
    db.rows(conn, "update category.tag set tag_info = %s where tag_id = %s", (cleaned, tag_id))


def update_file_path(
    conn: psycopg.Connection[Any],
    file_id: int,
    *,
    root_key: str | Path,
    rel_path: str | Path,
) -> None:
    db.rows(
        conn,
        "update category.file set root_key = %s, rel_path = %s where file_id = %s",
        (str(root_key), Path(rel_path).as_posix(), file_id),
    )


def guess_mime(name: str) -> str | None:
    mime, _ = mimetypes.guess_type(name)
    return mime


def file_by_path(
    conn: psycopg.Connection[Any],
    root_key: str,
    rel_path: str,
) -> dict[str, Any] | None:
    return db.one(
        conn,
        "select file_id, original_name from category.file where root_key = %s and rel_path = %s",
        (root_key, rel_path),
    )


def register_tree(
    conn: psycopg.Connection[Any],
    root: Path,
    *,
    tag_ids: Iterable[int] = (),
) -> dict[str, Any]:
    """把 root 下的文件原地登记；返回 created / skipped 列表。"""
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise ActionError(f"不是目录：{root}")
    created: list[str] = []
    skipped: list[dict[str, str]] = []
    tag_list = [int(t) for t in tag_ids]
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        if file_by_path(conn, str(root), rel) is not None:
            skipped.append({"path": rel, "reason": "已登记"})
            continue
        try:
            create_file_record(
                conn,
                root_key=root,
                rel_path=rel,
                original_name=path.name,
                mime=guess_mime(path.name),
                tag_ids=tag_list,
            )
        except ActionError as exc:
            skipped.append({"path": rel, "reason": str(exc)})
            continue
        created.append(rel)
    return {"created": created, "skipped": skipped}


def _tree_rel(rel_path: str | Path) -> str:
    rel = Path(rel_path).as_posix().strip("/")
    return "" if rel == "." else rel


def _tree_where(root_key: str | Path, rel: str) -> tuple[str, tuple[Any, ...]]:
    if not rel:
        return "root_key = %s", (str(root_key),)
    return "root_key = %s and (rel_path = %s or rel_path like %s)", (str(root_key), rel, f"{rel}/%")


def count_tree_records(
    conn: psycopg.Connection[Any],
    root_key: str | Path,
    rel_path: str | Path,
) -> int:
    where, params = _tree_where(root_key, _tree_rel(rel_path))
    row = db.one(conn, f"select count(*) as n from category.file where {where}", params)
    return int(row["n"]) if row else 0


def unregister_tree_records(
    conn: psycopg.Connection[Any],
    root_key: str | Path,
    rel_path: str | Path,
) -> list[int]:
    """注销目录（含子目录）下所有已登记文件，保留磁盘文件，返回 file_id。"""
    where, params = _tree_where(root_key, _tree_rel(rel_path))
    rows = db.rows(
        conn,
        f"delete from category.file where {where} returning file_id",
        params,
    )
    return [int(row["file_id"]) for row in rows]


def delete_tree_records(
    conn: psycopg.Connection[Any],
    root_key: str | Path,
    rel_path: str | Path,
) -> list[int]:
    return unregister_tree_records(conn, root_key, rel_path)


def move_tree_records(
    conn: psycopg.Connection[Any],
    root_key: str | Path,
    old_rel: str | Path,
    new_rel: str | Path,
) -> int:
    old = Path(old_rel).as_posix().strip("/")
    new = Path(new_rel).as_posix().strip("/")
    rows = db.rows(
        conn,
        """
        update category.file
        set rel_path = %s || substr(rel_path, length(%s) + 1)
        where root_key = %s and (rel_path = %s or rel_path like %s)
        returning file_id
        """,
        (new, old, str(root_key), old, f"{old}/%"),
    )
    return len(rows)


def ensure_relation(
    conn: psycopg.Connection[Any],
    tag_id: int,
    *,
    transitive: bool = False,
    reflexive: bool = False,
    is_symmetric: bool = False,
) -> None:
    """虚根必须能在 tag_rel.rel 里被引用：确保 relation 有一行。"""
    db.rows(
        conn,
        """
        insert into category.relation (tag_id, transitive, reflexive, is_symmetric)
        values (%s, %s, %s, %s)
        on conflict (tag_id) do nothing
        """,
        (tag_id, transitive, reflexive, is_symmetric),
    )


def add_file_edge(
    conn: psycopg.Connection[Any],
    src: int,
    dst: int,
    rel: int,
) -> None:
    if src == dst:
        raise ActionError("文件和它自己不能建立关系")
    db.rows(
        conn,
        """
        insert into category.file_rel (src, dst, rel)
        values (%s, %s, %s)
        on conflict do nothing
        """,
        (src, dst, rel),
    )


def relation_flags(conn: psycopg.Connection[Any], tag_id: int) -> dict[str, Any] | None:
    return db.one(
        conn,
        """
        select transitive, reflexive, is_symmetric
        from category.relation where tag_id = %s
        """,
        (tag_id,),
    )


def add_tag_edge(
    conn: psycopg.Connection[Any],
    src: int,
    dst: int,
    rel: int,
) -> None:
    if src == dst:
        raise ActionError("虚目录不能把自己作为子目录")
    db.rows(
        conn,
        """
        insert into category.tag_rel (src, dst, rel)
        values (%s, %s, %s)
        on conflict do nothing
        """,
        (src, dst, rel),
    )


def _virtual_graph(conn: psycopg.Connection[Any], root: int) -> tuple[dict[int, set[int]], dict[int, set[int]]]:
    edges = db.rows(conn, "select src, dst from category.tag_rel where rel = %s", (root,))
    children: dict[int, set[int]] = {}
    parents: dict[int, set[int]] = {}
    for edge in edges:
        src, dst = int(edge["src"]), int(edge["dst"])
        children.setdefault(src, set()).add(dst)
        parents.setdefault(dst, set()).add(src)
    return children, parents


def virtual_subtree(conn: psycopg.Connection[Any], root: int, start: int) -> set[int]:
    """返回以 start 为根的虚子树；要求是树（单父、无环）。"""
    if start == root:
        raise ActionError("虚根目录不能删除或抽出")
    children, parents = _virtual_graph(conn, root)
    if len(parents.get(start, ())) != 1:
        raise ActionError("该虚目录有多个父目录，不是树形结构")
    seen: set[int] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        if node in seen:
            raise ActionError("该虚目录成环，不是树形结构")
        seen.add(node)
        for child in children.get(node, ()):
            stack.append(child)
    for node in seen:
        if node == start:
            continue
        inside = parents.get(node, set()) & seen
        if len(inside) != 1:
            raise ActionError("该虚目录不是树形结构（存在多父节点）")
    return seen


def _descendants(conn: psycopg.Connection[Any], root: int, start: int) -> set[int]:
    children, _parents = _virtual_graph(conn, root)
    seen: set[int] = set()
    stack = [start]
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        stack.extend(children.get(node, ()))
    return seen


def virtual_move_node(
    conn: psycopg.Connection[Any], root: int, node: int, parent: int
) -> bool:
    """把虚目录挂到另一个父目录下（单父、无环）。"""
    if node == root:
        raise ActionError("虚根不能移动")
    if parent == node:
        raise ActionError("不能移动到自己下面")
    if parent in _descendants(conn, root, node):
        raise ActionError("不能移动到自己的子目录下")
    _children, parents = _virtual_graph(conn, root)
    if len(parents.get(node, ())) != 1:
        raise ActionError("该虚目录有多个父目录，不能移动")
    old = next(iter(parents[node]))
    if old == parent:
        return False
    taken = db.scalar(
        conn,
        "select 1 from category.tag_rel where src = %s and dst = %s and rel = %s",
        (parent, node, root),
    )
    if taken:
        raise ActionError("目标虚目录下已经有这个子目录")
    db.rows(
        conn,
        "update category.tag_rel set src = %s where src = %s and dst = %s and rel = %s",
        (parent, old, node, root),
    )
    return True


def virtual_copy_node(conn: psycopg.Connection[Any], root: int, node: int, parent: int) -> bool:
    """复制虚目录挂接（允许多父，后续按冗余显示处理）。"""
    if parent == node or parent in _descendants(conn, root, node):
        raise ActionError("不能复制到自己的子目录下")
    inserted = db.scalar(
        conn,
        """
        insert into category.tag_rel (src, dst, rel)
        values (%s, %s, %s)
        on conflict do nothing
        returning 1
        """,
        (parent, node, root),
    )
    return bool(inserted)


def virtual_delete(conn: psycopg.Connection[Any], root: int, start: int) -> int:
    subtree = virtual_subtree(conn, root, start)
    _children, parents = _virtual_graph(conn, root)
    parent = next(iter(parents[start]))
    branch = _descendants(conn, root, start)
    for sibling in _children.get(parent, set()) - {start}:
        if _descendants(conn, root, sibling) & branch:
            raise ActionError("该虚目录与其他虚目录递归共享后代，不能删除")
    db.rows(
        conn,
        "delete from category.file_tag where tag_id = any(%s) returning file_id",
        (list(subtree),),
    )
    db.rows(
        conn,
        """
        delete from category.tag_rel
        where rel = %s and (src = any(%s) or dst = any(%s))
        returning src
        """,
        (root, list(subtree), list(subtree)),
    )
    return len(subtree)


def virtual_extract(conn: psycopg.Connection[Any], root: int, start: int) -> int:
    """抽出到父目录：文件与子边改挂到父 tag，原 tag 保留为空。"""
    subtree = virtual_subtree(conn, root, start)
    _children, parents = _virtual_graph(conn, root)
    parent = next(iter(parents[start]))
    branch = _descendants(conn, root, start)
    for sibling in _children.get(parent, set()) - {start}:
        if _descendants(conn, root, sibling) & branch:
            raise ActionError("该虚目录与其他虚目录递归共享后代，不能抽出")
    for node in subtree:
        db.rows(
            conn,
            """
            insert into category.file_tag (file_id, tag_id)
            select file_id, %s from category.file_tag where tag_id = %s
            on conflict do nothing
            """,
            (parent, node),
        )
        db.rows(conn, "delete from category.file_tag where tag_id = %s", (node,))
        if node == parent:
            continue
        db.rows(
            conn,
            """
            insert into category.tag_rel (src, dst, rel)
            select %s, dst, rel from category.tag_rel
            where src = %s and rel = %s and dst <> %s
            on conflict do nothing
            """,
            (parent, node, root, parent),
        )
        db.rows(conn, "delete from category.tag_rel where src = %s and rel = %s", (node, root))
    return len(subtree)


def insert_account_record(
    conn: psycopg.Connection[Any],
    *,
    username: str,
    display_name: str,
    password_hash: str,
    is_owner: bool,
) -> dict[str, Any] | None:
    """Insert one web account; uniqueness and owner rules live in accounts."""

    return db.one(
        conn,
        """
        insert into category.account
            (username, display_name, password_hash, is_owner)
        values (%s, %s, %s, %s)
        returning account_id, username, display_name, is_owner
        """,
        (username, display_name, password_hash, bool(is_owner)),
    )


def purge_expired_sessions(conn: psycopg.Connection[Any]) -> None:
    conn.execute("delete from category.account_session where expires_at <= now()")


def insert_account_session(
    conn: psycopg.Connection[Any],
    token_hash: str,
    account_id: int,
    expires_at: Any,
) -> None:
    conn.execute(
        """
        insert into category.account_session (token_hash, account_id, expires_at)
        values (%s, %s, %s)
        """,
        (token_hash, int(account_id), expires_at),
    )


def delete_account_session(conn: psycopg.Connection[Any], token_hash: str) -> None:
    conn.execute(
        "delete from category.account_session where token_hash = %s",
        (token_hash,),
    )


def insert_library_group(
    conn: psycopg.Connection[Any],
    group_name: str,
    owner_account_id: int,
) -> dict[str, Any] | None:
    return db.one(
        conn,
        """
        insert into category.library_group (group_name, owner_account_id)
        values (%s, %s)
        returning group_id, group_name, owner_account_id
        """,
        (group_name, int(owner_account_id)),
    )


def add_group_member(
    conn: psycopg.Connection[Any],
    group_id: int,
    account_id: int,
) -> None:
    conn.execute(
        """
        insert into category.group_member (group_id, account_id)
        values (%s, %s)
        on conflict do nothing
        """,
        (int(group_id), int(account_id)),
    )


def remove_group_member(
    conn: psycopg.Connection[Any],
    group_id: int,
    account_id: int,
) -> None:
    conn.execute(
        "delete from category.group_member where group_id = %s and account_id = %s",
        (int(group_id), int(account_id)),
    )


def delete_file_acl(conn: psycopg.Connection[Any], file_id: int) -> None:
    conn.execute("delete from category.file_acl where file_id = %s", (int(file_id),))


def upsert_file_acl(
    conn: psycopg.Connection[Any],
    *,
    file_id: int,
    read_scope: str,
    read_group_id: int | None,
    download_scope: str,
    download_group_id: int | None,
    updated_by: int | None,
) -> None:
    conn.execute(
        """
        insert into category.file_acl
            (file_id, read_scope, read_group_id,
             download_scope, download_group_id, updated_by)
        values (%s, %s, %s, %s, %s, %s)
        on conflict (file_id) do update
        set read_scope = excluded.read_scope,
            read_group_id = excluded.read_group_id,
            download_scope = excluded.download_scope,
            download_group_id = excluded.download_group_id,
            updated_by = excluded.updated_by,
            updated_at = now()
        """,
        (
            int(file_id),
            read_scope,
            read_group_id,
            download_scope,
            download_group_id,
            updated_by,
        ),
    )


def delete_tag_acl(conn: psycopg.Connection[Any], tag_id: int) -> None:
    conn.execute("delete from category.tag_acl where tag_id = %s", (int(tag_id),))


def upsert_tag_acl(
    conn: psycopg.Connection[Any],
    *,
    tag_id: int,
    read_scope: str,
    read_group_id: int | None,
    updated_by: int | None,
) -> None:
    conn.execute(
        """
        insert into category.tag_acl
            (tag_id, read_scope, read_group_id, updated_by)
        values (%s, %s, %s, %s)
        on conflict (tag_id) do update
        set read_scope = excluded.read_scope,
            read_group_id = excluded.read_group_id,
            updated_by = excluded.updated_by,
            updated_at = now()
        """,
        (int(tag_id), read_scope, read_group_id, updated_by),
    )
