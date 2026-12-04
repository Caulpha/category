"""只读服务层：页面需要的数据一次组装好，界面不写 SQL。

写入函数之后再补；当前先覆盖 M1 的读取路径。
"""

from __future__ import annotations

import os
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import psycopg

from . import db
from .paths import data_home

#: 受管根；``default/`` 存放未指定路径的文件，目录页不显示。源码运行时
#: 保持在仓库根，安装后的包使用 XDG 数据目录，避免写 site-packages。
MANAGED_ROOT = data_home() / "file"
DEFAULT_DIR = MANAGED_ROOT / "default"


def ensure_managed_dirs() -> None:
    """创建受管根与 default 目录（幂等）。"""
    DEFAULT_DIR.mkdir(parents=True, exist_ok=True)


def _registered_files(
    conn: psycopg.Connection[Any], root: Path, rel_paths: list[str]
) -> dict[str, dict[str, Any]]:
    """Return registered-file rows for one directory in a single query."""
    if not rel_paths:
        return {}
    rows = db.rows(
        conn,
        """
        select f.rel_path, f.file_id, f.mime,
               count(ft.tag_id)::int as tag_count
        from category.file f
        left join category.file_tag ft on ft.file_id = f.file_id
        where f.root_key = %s and f.rel_path = any(%s)
        group by f.file_id, f.rel_path, f.mime
        """,
        (str(root), rel_paths),
    )
    return {str(row["rel_path"]): row for row in rows}


def resolve_root(path: str | Path, roots: Iterable[str | Path] | None = None) -> Path:
    """返回 ``path`` 所属的最具体登记根，找不到时退回 ``path`` 本身。

    调用方只提供候选根，不再自己判断某一层目录属于哪个根；嵌套目录
    因此不会把 ``root_key`` 误算成当前子目录。
    """
    target = Path(path).expanduser().resolve()
    candidates: list[Path] = []
    for item in roots or (MANAGED_ROOT,):
        base = Path(item).expanduser().resolve()
        if target == base or base in target.parents:
            candidates.append(base)
    if not candidates:
        return target
    return max(candidates, key=lambda item: len(item.parts))


def list_dir(
    conn: psycopg.Connection[Any],
    path: str | Path | None = None,
    *,
    roots: Iterable[str | Path],
) -> dict[str, Any]:
    """列出一个目录的直接子项，并补上数据库里的注册状态。

    目录是磁盘的真源；没有 ``file`` 行的文件仍会列出，标记为未登记。
    ``roots`` 是候选登记根；服务层负责选出最具体的一个，避免调用方
    在嵌套目录里自己算错根。``default/`` 是受管根的保留目录，在受管根
    下不显示。
    """
    directory = Path(path).expanduser() if path else MANAGED_ROOT
    try:
        directory = directory.resolve()
    except OSError as exc:
        return {"path": str(directory), "root": None, "entries": [], "error": str(exc)}

    base = resolve_root(directory, roots)

    if not directory.is_dir():
        return {"path": str(directory), "root": str(base), "entries": [],
                "error": f"不是目录：{directory}"}

    try:
        scanned = sorted(
            os.scandir(directory),
            key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
        )
    except OSError as exc:
        return {"path": str(directory), "root": str(base), "entries": [],
                "error": f"无法读取目录：{exc.strerror or exc}"}

    entries: list[dict[str, Any]] = []
    rel_paths: list[str] = []
    pending: list[tuple[Any, str]] = []
    for entry in scanned:
        if entry.is_symlink():
            continue
        is_dir = entry.is_dir(follow_symlinks=False)
        if is_dir and directory == MANAGED_ROOT.resolve() and entry.name == "default":
            continue
        rel_path = os.path.relpath(entry.path, str(base))
        if not is_dir:
            rel_paths.append(rel_path)
            pending.append((entry, rel_path))
        entries.append({
            "name": entry.name,
            "path": entry.path,
            "is_dir": is_dir,
            "size": None if is_dir else entry.stat(follow_symlinks=False).st_size,
            "registered": False,
            "file_id": None,
            "mime": None,
            "tag_count": 0,
        })

    registered = _registered_files(conn, base, rel_paths)
    by_path = {item["path"]: item for item in entries}
    for entry, rel_path in pending:
        row = registered.get(rel_path)
        if row is None:
            continue
        by_path[entry.path].update({
            "registered": True,
            "file_id": row["file_id"],
            "mime": row["mime"],
            "tag_count": row["tag_count"],
        })

    return {"path": str(directory), "root": str(base), "entries": entries, "error": None}


def list_tags(conn: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    return db.rows(
        conn,
        """
        select t.tag_id, t.tag_name, t.tag_info,
               (r.tag_id is not null) as is_relation
        from category.tag t
        left join category.relation r on r.tag_id = t.tag_id
        order by lower(t.tag_name), t.tag_id
        """,
    )


def list_files(conn: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    return db.rows(
        conn,
        """
        select file_id, root_key, rel_path, original_name, mime
        from category.file
        order by file_id
        """,
    )


def get_tag(conn: psycopg.Connection[Any], tag_id: int) -> dict[str, Any] | None:
    return db.one(
        conn,
        """
        select t.tag_id, t.tag_name, t.tag_info,
               coalesce(r.transitive, false) as transitive,
               coalesce(r.reflexive, false) as reflexive,
               coalesce(r.is_symmetric, false) as is_symmetric
        from category.tag t
        left join category.relation r on r.tag_id = t.tag_id
        where t.tag_id = %s
        """,
        (tag_id,),
    )


def file_page(conn: psycopg.Connection[Any], file_id: int) -> dict[str, Any] | None:
    file_row = db.one(
        conn,
        """
        select file_id, sha256, mime, root_key, rel_path, original_name
        from category.file where file_id = %s
        """,
        (file_id,),
    )
    if file_row is None:
        return None
    return {
        "file": file_row,
        "tags": db.rows(
            conn,
            """
            select t.tag_id, t.tag_name, t.tag_info
            from category.file_tag ft
            join category.tag t on t.tag_id = ft.tag_id
            where ft.file_id = %s
            order by lower(t.tag_name), t.tag_id
            """,
            (file_id,),
        ),
        "edges_out": db.rows(
            conn,
            """
            select fr.rel, rt.tag_name as rel_name,
                   f.file_id as other_id, f.original_name as other_name,
                   f.rel_path as other_path, f.root_key as other_root
            from category.file_rel fr
            join category.tag rt on rt.tag_id = fr.rel
            join category.file f on f.file_id = fr.dst
            where fr.src = %s
            order by lower(rt.tag_name), f.file_id
            """,
            (file_id,),
        ),
        "edges_in": db.rows(
            conn,
            """
            select fr.rel, rt.tag_name as rel_name,
                   f.file_id as other_id, f.original_name as other_name,
                   f.rel_path as other_path, f.root_key as other_root
            from category.file_rel fr
            join category.tag rt on rt.tag_id = fr.rel
            join category.file f on f.file_id = fr.src
            where fr.dst = %s
            order by lower(rt.tag_name), f.file_id
            """,
            (file_id,),
        ),
    }


def tag_page(conn: psycopg.Connection[Any], tag_id: int) -> dict[str, Any] | None:
    tag_row = get_tag(conn, tag_id)
    if tag_row is None:
        return None
    return {
        "tag": tag_row,
        "files": db.rows(
            conn,
            """
            select f.file_id, f.original_name, f.rel_path, f.mime
            from category.file_tag ft
            join category.file f on f.file_id = ft.file_id
            where ft.tag_id = %s
            order by lower(coalesce(f.original_name, f.rel_path)), f.file_id
            """,
            (tag_id,),
        ),
        "edges_out": db.rows(
            conn,
            """
            select tr.rel, rt.tag_name as rel_name,
                   t.tag_id as other_id, t.tag_name as other_name
            from category.tag_rel tr
            join category.tag rt on rt.tag_id = tr.rel
            join category.tag t on t.tag_id = tr.dst
            where tr.src = %s
            order by lower(rt.tag_name), lower(t.tag_name), t.tag_id
            """,
            (tag_id,),
        ),
        "edges_in": db.rows(
            conn,
            """
            select tr.rel, rt.tag_name as rel_name,
                   t.tag_id as other_id, t.tag_name as other_name
            from category.tag_rel tr
            join category.tag rt on rt.tag_id = tr.rel
            join category.tag t on t.tag_id = tr.src
            where tr.dst = %s
            order by lower(rt.tag_name), lower(t.tag_name), t.tag_id
            """,
            (tag_id,),
        ),
        "rel_tag_edges": db.rows(
            conn,
            """
            select tr.src as src_id, s.tag_name as src_name,
                   tr.dst as dst_id, d.tag_name as dst_name
            from category.tag_rel tr
            join category.tag s on s.tag_id = tr.src
            join category.tag d on d.tag_id = tr.dst
            where tr.rel = %s
            order by lower(s.tag_name), lower(d.tag_name), tr.dst
            """,
            (tag_id,),
        ),
        "rel_file_edges": db.rows(
            conn,
            """
            select fr.src as src_id,
                   coalesce(s.original_name, s.rel_path) as src_name,
                   fr.dst as dst_id,
                   coalesce(d.original_name, d.rel_path) as dst_name
            from category.file_rel fr
            join category.file s on s.file_id = fr.src
            join category.file d on d.file_id = fr.dst
            where fr.rel = %s
            order by lower(coalesce(s.original_name, s.rel_path)),
                     lower(coalesce(d.original_name, d.rel_path)), fr.dst
            """,
            (tag_id,),
        ),
    }


def graph_directory_tags(conn: psycopg.Connection[Any]) -> list[dict[str, Any]]:
    """Tags that participate in file-to-file relations, for the graph tree."""
    return db.rows(
        conn,
        """
        select t.tag_id, t.tag_name, count(*) as edge_count
        from category.file_rel fr
        join category.tag t on t.tag_id = fr.rel
        group by t.tag_id, t.tag_name
        order by lower(t.tag_name), t.tag_id
        """,
    )


def graph_directory(conn: psycopg.Connection[Any], tag_id: int) -> dict[str, Any] | None:
    """Build the directed file tree for one tag: file1 -> file2 means parent -> child."""
    tag = db.one(conn, "select tag_id, tag_name from category.tag where tag_id = %s", (tag_id,))
    if tag is None:
        return None
    rows = db.rows(
        conn,
        """
        select fr.src, fr.dst,
               coalesce(s.original_name, s.rel_path) as src_name,
               s.rel_path as src_path, s.mime as src_mime, s.root_key as src_root,
               coalesce(d.original_name, d.rel_path) as dst_name,
               d.rel_path as dst_path, d.mime as dst_mime, d.root_key as dst_root
        from category.file_rel fr
        join category.file s on s.file_id = fr.src
        join category.file d on d.file_id = fr.dst
        where fr.rel = %s
        order by lower(coalesce(s.original_name, s.rel_path)),
                 lower(coalesce(d.original_name, d.rel_path)), fr.dst
        limit 200
        """,
        (tag_id,),
    )
    nodes: dict[int, dict[str, Any]] = {}
    children: dict[int, list[int]] = {}
    incoming: set[int] = set()
    for row in rows:
        src = int(row["src"])
        dst = int(row["dst"])
        nodes.setdefault(src, _graph_file_node(src, row, "src"))
        nodes.setdefault(dst, _graph_file_node(dst, row, "dst"))
        bucket = children.setdefault(src, [])
        if dst not in bucket:
            bucket.append(dst)
        incoming.add(dst)
    roots = sorted(file_id for file_id in nodes if file_id not in incoming)
    if nodes and not roots:
        roots = [min(nodes)]
    return {
        "tag_id": int(tag["tag_id"]),
        "tag_name": str(tag["tag_name"]),
        "nodes": nodes,
        "children": children,
        "roots": roots,
    }


#: Process-local cache of graph_directory() trees.  Invalidation is driven by
#: category.graph_revision / graph_meta_revision, which database triggers bump
#: when file_rel or display metadata changes.
_GRAPH_DIRECTORY_CACHE: "OrderedDict[tuple[str, int], tuple[int, int, dict[str, Any]]]" = (
    OrderedDict()
)
_GRAPH_DIRECTORY_CACHE_LIMIT = 64


def clear_graph_directory_cache() -> None:
    """Drop the process-local graph directory cache (used by tests/restore)."""
    _GRAPH_DIRECTORY_CACHE.clear()


def _graph_cache_key(conn: psycopg.Connection[Any], tag_id: int) -> tuple[str, int]:
    return (str(conn.info.dbname), int(tag_id))


def _graph_cache_revisions(
    conn: psycopg.Connection[Any], tag_ids: list[int]
) -> tuple[int, dict[int, int]]:
    meta = db.scalar(conn, "select revision from category.graph_meta_revision where id")
    revisions: dict[int, int] = {}
    if tag_ids:
        rows = db.rows(
            conn,
            """
            select tag_id, revision
            from category.graph_revision
            where tag_id = any(%s::bigint[])
            """,
            (tag_ids,),
        )
        revisions = {int(row["tag_id"]): int(row["revision"]) for row in rows}
    return int(meta or 0), revisions


def graph_directories_cached(
    conn: psycopg.Connection[Any] | None,
    tag_ids: Iterable[int],
) -> dict[int, dict[str, Any] | None]:
    """Return graph_directory() results, reusing unchanged revisions.

    The cache is keyed by database name and tag id.  A single revision query
    covers all roots; only tags whose relation or metadata revision changed
    execute the expensive directory query.
    """
    ids = list(dict.fromkeys(int(tag_id) for tag_id in tag_ids))
    if not ids:
        return {}
    if conn is None:
        return {tag_id: graph_directory(conn, tag_id) for tag_id in ids}

    meta_rev, revisions = _graph_cache_revisions(conn, ids)
    result: dict[int, dict[str, Any] | None] = {}
    for tag_id in ids:
        key = _graph_cache_key(conn, tag_id)
        relation_rev = revisions.get(tag_id, 0)
        cached = _GRAPH_DIRECTORY_CACHE.get(key)
        if cached is not None and cached[0] == relation_rev and cached[1] == meta_rev:
            _GRAPH_DIRECTORY_CACHE.move_to_end(key)
            result[tag_id] = cached[2]
            continue
        data = graph_directory(conn, tag_id)
        if data is not None:
            _GRAPH_DIRECTORY_CACHE[key] = (relation_rev, meta_rev, data)
            _GRAPH_DIRECTORY_CACHE.move_to_end(key)
            while len(_GRAPH_DIRECTORY_CACHE) > _GRAPH_DIRECTORY_CACHE_LIMIT:
                _GRAPH_DIRECTORY_CACHE.popitem(last=False)
        result[tag_id] = data
    return result


def graph_directory_cached(
    conn: psycopg.Connection[Any] | None,
    tag_id: int,
) -> dict[str, Any] | None:
    """Cached single-root variant of :func:`graph_directories_cached`."""
    return graph_directories_cached(conn, [tag_id]).get(int(tag_id))


def root_graph(
    conn: psycopg.Connection[Any], tag_id: int, source: str = "virtual"
) -> dict[str, Any]:
    """Graph of a virtual/graph directory root without the root relation tag."""
    tag = get_tag(conn, tag_id)
    if tag is None:
        return {
            "title": "关系图",
            "center": None,
            "nodes": [],
            "edges": [],
            "empty": "标签不存在",
            "edge_info": False,
        }
    if source == "graph":
        tree = graph_directory_cached(conn, tag_id)
        if tree is None:
            return {
                "title": "关系图",
                "center": None,
                "nodes": [],
                "edges": [],
                "empty": "图目录不存在",
                "edge_info": False,
            }
        nodes = [
            {**node, "key": f"f{file_id}", "kind": "file", "center": False}
            for file_id, node in tree["nodes"].items()
        ]
        edges = [
            {"src": f"f{src}", "dst": f"f{dst}", "label": "", "info": ""}
            for src, children in tree["children"].items()
            for dst in children
        ]
        return {
            "title": f"关系图：{tag['tag_name']}",
            "center": None,
            "nodes": nodes,
            "edges": edges,
            "empty": "这个图目录还没有单元",
            "edge_info": False,
        }

    tag_rows = db.rows(
        conn,
        """
        select tr.src, tr.dst,
               s.tag_name as src_name, s.tag_info as src_info,
               d.tag_name as dst_name, d.tag_info as dst_info
        from category.tag_rel tr
        join category.tag s on s.tag_id = tr.src
        join category.tag d on d.tag_id = tr.dst
        where tr.rel = %s and (tr.src <> %s or tr.dst <> %s)
        order by lower(s.tag_name), lower(d.tag_name), tr.dst
        limit 200
        """,
        (tag_id, tag_id, tag_id),
    )
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    for row in tag_rows:
        src, dst = int(row["src"]), int(row["dst"])
        if src != tag_id:
            nodes.setdefault(
                f"t{src}",
                {"key": f"t{src}", "kind": "tag", "label": row["src_name"], "tag_id": src},
            )
        if dst != tag_id:
            nodes.setdefault(
                f"t{dst}",
                {"key": f"t{dst}", "kind": "tag", "label": row["dst_name"], "tag_id": dst},
            )
        if src != tag_id and dst != tag_id:
            edges.append({"src": f"t{src}", "dst": f"t{dst}", "label": "", "info": ""})

    file_rows = db.rows(
        conn,
        """
        select ft.tag_id, f.file_id,
               coalesce(f.original_name, f.rel_path) as name,
               f.rel_path, f.mime, f.root_key
        from category.file_tag ft
        join category.file f on f.file_id = ft.file_id
        where ft.tag_id = %s
           or ft.tag_id in (
               select tr.src from category.tag_rel tr where tr.rel = %s
               union
               select tr.dst from category.tag_rel tr where tr.rel = %s
           )
        order by lower(coalesce(f.original_name, f.rel_path)), f.file_id
        limit 200
        """,
        (tag_id, tag_id, tag_id),
    )
    for row in file_rows:
        file_id = int(row["file_id"])
        key = f"f{file_id}"
        nodes.setdefault(
            key,
            {
                "key": key,
                "kind": "file",
                "label": row["name"] or row["rel_path"],
                "file_id": file_id,
                "rel_path": row["rel_path"],
                "mime": row["mime"],
                "root_key": row["root_key"],
                "path": str(Path(row["root_key"]) / row["rel_path"]),
            },
        )
        parent = f"t{row['tag_id']}"
        if parent in nodes:
            edges.append({"src": parent, "dst": key, "label": "", "info": ""})

    return {
        "title": f"关系图：{tag['tag_name']}",
        "center": None,
        "nodes": list(nodes.values()),
        "edges": edges,
        "empty": "这个虚目录还没有单元",
        "edge_info": False,
    }


def _graph_file_node(file_id: int, row: dict[str, Any], side: str) -> dict[str, Any]:
    return {
        "file_id": file_id,
        "label": str(row[f"{side}_name"] or row[f"{side}_path"]),
        "rel_path": str(row[f"{side}_path"]),
        "path": str(Path(row[f"{side}_root"]) / row[f"{side}_path"]),
        "mime": row[f"{side}_mime"],
    }


def file_graph(
    conn: psycopg.Connection[Any],
    file_id: int,
    mode: str = "both",
) -> dict[str, Any]:
    """One-hop file-to-file graph; mode picks outgoing, incoming, or both."""
    if mode not in {"out", "in", "both"}:
        mode = "both"
    center = db.one(
        conn,
        """
        select file_id, original_name, rel_path, mime, root_key
        from category.file where file_id = %s
        """,
        (file_id,),
    )
    if center is None:
        return {
            "title": "文件关系",
            "center": None,
            "nodes": [],
            "edges": [],
            "empty": "文件不存在",
            "mode": mode,
        }
    if mode == "out":
        condition = "fr.src = %s"
        params: tuple[Any, ...] = (file_id,)
    elif mode == "in":
        condition = "fr.dst = %s"
        params = (file_id,)
    else:
        condition = "(fr.src = %s or fr.dst = %s)"
        params = (file_id, file_id)
    rows = db.rows(
        conn,
        f"""
        select fr.rel, rt.tag_name as rel_name, rt.tag_info as rel_info,
               fr.src, fr.dst,
               s.original_name as src_name, s.rel_path as src_path,
               s.mime as src_mime, s.root_key as src_root,
               d.original_name as dst_name, d.rel_path as dst_path,
               d.mime as dst_mime, d.root_key as dst_root
        from category.file_rel fr
        join category.tag rt on rt.tag_id = fr.rel
        join category.file s on s.file_id = fr.src
        join category.file d on d.file_id = fr.dst
        where {condition}
        order by lower(rt.tag_name), fr.src, fr.dst
        limit 100
        """,
        params,
    )
    nodes: dict[str, dict[str, Any]] = {
        f"f{file_id}": {
            "key": f"f{file_id}",
            "kind": "file",
            "label": center["original_name"] or center["rel_path"],
            "center": True,
            "file_id": file_id,
            "rel_path": center["rel_path"],
            "mime": center["mime"],
            "root_key": center["root_key"],
            "path": str(Path(center["root_key"]) / center["rel_path"]),
        }
    }
    edges: list[dict[str, Any]] = []
    for row in rows:
        src = f"f{row['src']}"
        dst = f"f{row['dst']}"
        nodes.setdefault(
            src,
            {
                "key": src,
                "kind": "file",
                "label": row["src_name"] or row["src_path"],
                "center": False,
                "file_id": row["src"],
                "rel_path": row["src_path"],
                "mime": row["src_mime"],
                "root_key": row["src_root"],
                "path": str(Path(row["src_root"]) / row["src_path"]),
            },
        )
        nodes.setdefault(
            dst,
            {
                "key": dst,
                "kind": "file",
                "label": row["dst_name"] or row["dst_path"],
                "center": False,
                "file_id": row["dst"],
                "rel_path": row["dst_path"],
                "mime": row["dst_mime"],
                "root_key": row["dst_root"],
                "path": str(Path(row["dst_root"]) / row["dst_path"]),
            },
        )
        edges.append(
            {
                "src": src,
                "dst": dst,
                "label": row["rel_name"],
                "info": row["rel_info"] or "",
            }
        )
    name = nodes[f"f{file_id}"]["label"]
    if mode == "out":
        title = f"作为源：{name}"
        empty = "这个文件还没有作为源的文件关系"
    elif mode == "in":
        title = f"作为靶：{name}"
        empty = "这个文件还没有作为靶的文件关系"
    else:
        title = f"文件关系：{name}"
        empty = "这个文件还没有文件间的 tag 关系"
    return {
        "title": title,
        "center": f"f{file_id}",
        "nodes": list(nodes.values()),
        "edges": edges,
        "empty": empty,
        "mode": mode,
    }


def file_graph_depth(
    conn: psycopg.Connection[Any],
    file_id: int,
    depth: int = 1,
    mode: str = "both",
    *,
    max_nodes: int = 200,
) -> dict[str, Any]:
    """Expand the one-hop file graph to two or three hops.

    Neighbour expansion always uses ``both`` so an edge is visible from either
    endpoint regardless of the original direction mode.  ``max_nodes`` is a
    hard safety cap for pathological graphs.
    """
    depth = max(1, min(int(depth), 3))
    graph = file_graph(conn, file_id, mode)
    if depth == 1 or graph.get("center") is None:
        graph["depth"] = depth
        return graph

    nodes: dict[str, dict[str, Any]] = {
        str(node["key"]): node for node in graph.get("nodes") or []
    }
    edges: dict[tuple[str, str, str], dict[str, Any]] = {
        (str(edge["src"]), str(edge["dst"]), str(edge.get("label") or "")): edge
        for edge in graph.get("edges") or []
    }
    visited: set[int] = {file_id}
    frontier: set[int] = {file_id}
    truncated = False

    for _ in range(depth):
        next_frontier: set[int] = set()
        for current in sorted(frontier):
            if len(nodes) >= max_nodes:
                truncated = True
                break
            neighbour_graph = file_graph(conn, current, "both")
            for node in neighbour_graph.get("nodes") or []:
                key = str(node["key"])
                if key not in nodes:
                    if len(nodes) >= max_nodes:
                        truncated = True
                        break
                    nodes[key] = node
                node_file_id = node.get("file_id")
                if isinstance(node_file_id, int) and node_file_id not in visited:
                    next_frontier.add(node_file_id)
            for edge in neighbour_graph.get("edges") or []:
                key = (
                    str(edge["src"]),
                    str(edge["dst"]),
                    str(edge.get("label") or ""),
                )
                edges.setdefault(key, edge)
        frontier = next_frontier - visited
        visited |= frontier
        if not frontier or truncated:
            break

    result = dict(graph)
    result["nodes"] = list(nodes.values())
    result["edges"] = list(edges.values())
    result["depth"] = depth
    result["truncated"] = truncated
    return result


def tag_graph(conn: psycopg.Connection[Any], tag_id: int, mode: str = "both") -> dict[str, Any]:
    """Tag-centric graph: out, in, both, or relation instances."""
    tag = get_tag(conn, tag_id)
    if tag is None:
        return {
            "title": "标签关系",
            "center": None,
            "nodes": [],
            "edges": [],
            "empty": "标签不存在",
            "is_relation": False,
        }
    is_relation = db.one(
        conn, "select 1 from category.relation where tag_id = %s", (tag_id,)
    ) is not None
    if mode not in {"out", "in", "both", "relation"}:
        mode = "both"
    if mode == "relation":
        if not is_relation:
            return {
                "title": f"关系：{tag['tag_name']}",
                "center": None,
                "nodes": [],
                "edges": [],
                "empty": "这个标签不是关系",
                "is_relation": False,
            }
        tag_rows = db.rows(
            conn,
            """
            select tr.src as src_id, s.tag_name as src_name,
                   tr.dst as dst_id, d.tag_name as dst_name
            from category.tag_rel tr
            join category.tag s on s.tag_id = tr.src
            join category.tag d on d.tag_id = tr.dst
            where tr.rel = %s
            order by lower(s.tag_name), lower(d.tag_name), tr.dst
            limit 100
            """,
            (tag_id,),
        )
        file_rows = db.rows(
            conn,
            """
            select fr.src as src_id,
                   coalesce(s.original_name, s.rel_path) as src_name,
                   s.rel_path as src_path, s.mime as src_mime,
                   s.root_key as src_root,
                   fr.dst as dst_id,
                   coalesce(d.original_name, d.rel_path) as dst_name,
                   d.rel_path as dst_path, d.mime as dst_mime,
                   d.root_key as dst_root
            from category.file_rel fr
            join category.file s on s.file_id = fr.src
            join category.file d on d.file_id = fr.dst
            where fr.rel = %s
            order by lower(coalesce(s.original_name, s.rel_path)),
                     lower(coalesce(d.original_name, d.rel_path)), fr.dst
            limit 100
            """,
            (tag_id,),
        )
        nodes: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        for row in tag_rows:
            src, dst = f"t{row['src_id']}", f"t{row['dst_id']}"
            nodes.setdefault(
                src,
                {
                    "key": src,
                    "kind": "tag",
                    "label": row["src_name"],
                    "center": False,
                    "tag_id": row["src_id"],
                },
            )
            nodes.setdefault(
                dst,
                {
                    "key": dst,
                    "kind": "tag",
                    "label": row["dst_name"],
                    "center": False,
                    "tag_id": row["dst_id"],
                },
            )
            edges.append(
                {"src": src, "dst": dst, "label": tag["tag_name"], "info": tag["tag_info"] or ""}
            )
        for row in file_rows:
            src, dst = f"f{row['src_id']}", f"f{row['dst_id']}"
            nodes.setdefault(
                src,
                {
                    "key": src,
                    "kind": "file",
                    "label": row["src_name"],
                    "center": False,
                    "file_id": row["src_id"],
                    "rel_path": row["src_path"],
                    "mime": row["src_mime"],
                    "root_key": row["src_root"],
                    "path": str(Path(row["src_root"]) / row["src_path"]),
                },
            )
            nodes.setdefault(
                dst,
                {
                    "key": dst,
                    "kind": "file",
                    "label": row["dst_name"],
                    "center": False,
                    "file_id": row["dst_id"],
                    "rel_path": row["dst_path"],
                    "mime": row["dst_mime"],
                    "root_key": row["dst_root"],
                    "path": str(Path(row["dst_root"]) / row["dst_path"]),
                },
            )
            edges.append(
                {"src": src, "dst": dst, "label": tag["tag_name"], "info": tag["tag_info"] or ""}
            )
        return {
            "title": f"关系：{tag['tag_name']}",
            "center": None,
            "nodes": list(nodes.values()),
            "edges": edges,
            "empty": "这个关系还没有实例",
            "is_relation": True,
        }

    if mode == "out":
        condition = "tr.src = %s"
    elif mode == "in":
        condition = "tr.dst = %s"
    else:
        condition = "(tr.src = %s or tr.dst = %s)"
    params: tuple[Any, ...] = (tag_id,) if mode in {"out", "in"} else (tag_id, tag_id)
    rows = db.rows(
        conn,
        f"""
        select tr.src, tr.dst,
               rt.tag_name as rel_name, rt.tag_info as rel_info,
               other.tag_id as other_id, other.tag_name as other_name
        from category.tag_rel tr
        join category.tag rt on rt.tag_id = tr.rel
        join category.tag other on other.tag_id =
             case when tr.src = %s then tr.dst else tr.src end
        where {condition}
        order by lower(other.tag_name), other.tag_id
        limit 100
        """,
        (tag_id, *params),
    )
    center = f"t{tag_id}"
    nodes: dict[str, dict[str, Any]] = {
        center: {
            "key": center,
            "kind": "tag",
            "label": tag["tag_name"],
            "center": True,
            "tag_id": tag_id,
        }
    }
    edges: list[dict[str, Any]] = []
    for row in rows:
        other = f"t{row['other_id']}"
        nodes.setdefault(
            other,
            {
                "key": other,
                "kind": "tag",
                "label": row["other_name"],
                "center": False,
                "tag_id": row["other_id"],
            },
        )
        src = f"t{row['src']}"
        dst = f"t{row['dst']}"
        edges.append(
            {
                "src": src,
                "dst": dst,
                "label": row["rel_name"],
                "info": row["rel_info"] or "",
            }
        )
    return {
        "title": f"标签关系：{tag['tag_name']}",
        "center": center,
        "nodes": list(nodes.values()),
        "edges": edges,
        "empty": "这个标签还没有关系边",
        "is_relation": is_relation,
    }


def _virtual_edges(conn: psycopg.Connection[Any], root: int, symmetric: bool) -> list[dict[str, Any]]:
    rows = db.rows(
        conn,
        "select src, dst from category.tag_rel where rel = %s",
        (root,),
    )
    if not symmetric:
        return rows
    normal = []
    for row in rows:
        a, b = int(row["src"]), int(row["dst"])
        normal.append({"src": min(a, b), "dst": max(a, b)})
    return normal


def _tag_row(conn: psycopg.Connection[Any], tag_id: int) -> dict[str, Any] | None:
    return db.one(
        conn,
        "select tag_id, tag_name, tag_info from category.tag where tag_id = %s",
        (tag_id,),
    )


def _tag_rows(
    conn: psycopg.Connection[Any], tag_ids: Iterable[int]
) -> dict[int, dict[str, Any]]:
    """Fetch several virtual-child tag rows in one query."""
    ids = list(dict.fromkeys(int(tag_id) for tag_id in tag_ids))
    if not ids:
        return {}
    rows = db.rows(
        conn,
        """
        select tag_id, tag_name, tag_info
        from category.tag
        where tag_id = any(%s)
        """,
        (ids,),
    )
    return {int(row["tag_id"]): row for row in rows}


def _virtual_files(conn: psycopg.Connection[Any], tag_id: int) -> list[dict[str, Any]]:
    return db.rows(
        conn,
        """
        select f.file_id, f.original_name, f.rel_path, f.root_key, f.mime
        from category.file_tag ft
        join category.file f on f.file_id = ft.file_id
        where ft.tag_id = %s
        order by lower(coalesce(f.original_name, f.rel_path)), f.file_id
        """,
        (tag_id,),
    )


def virtual_root(conn: psycopg.Connection[Any], root_tag_id: int) -> dict[str, Any] | None:
    """虚根：文件 + 直接 (Tag, t, Tag) 子目录 + 各连通分量入度为 0 的根。"""
    tag = _tag_row(conn, root_tag_id)
    if tag is None:
        return None
    rel = db.one(
        conn,
        "select is_symmetric from category.relation where tag_id = %s",
        (root_tag_id,),
    )
    symmetric = bool(rel and rel["is_symmetric"])
    edges = _virtual_edges(conn, root_tag_id, symmetric)
    nodes: set[int] = set()
    indeg: dict[int, int] = {}
    direct: list[int] = []
    for edge in edges:
        src, dst = int(edge["src"]), int(edge["dst"])
        nodes.update((src, dst))
        indeg[dst] = indeg.get(dst, 0) + 1
        if src == root_tag_id and dst != root_tag_id and dst not in direct:
            direct.append(dst)
    for node in nodes:
        indeg.setdefault(node, 0)
    roots = [node for node in nodes if indeg[node] == 0 and node != root_tag_id]
    children: list[int] = []
    for node in direct + sorted(roots):
        if node != root_tag_id and node not in children:
            children.append(node)
    child_map = _tag_rows(conn, children)
    child_rows = [child_map[c] for c in children if c in child_map]
    return {
        "tag": tag,
        "symmetric": symmetric,
        "files": _virtual_files(conn, root_tag_id),
        "children": child_rows,
    }


def virtual_node(
    conn: psycopg.Connection[Any],
    root_tag_id: int,
    node_tag_id: int,
) -> dict[str, Any] | None:
    tag = _tag_row(conn, node_tag_id)
    if tag is None:
        return None
    rel = db.one(
        conn,
        "select is_symmetric from category.relation where tag_id = %s",
        (root_tag_id,),
    )
    symmetric = bool(rel and rel["is_symmetric"])
    edges = _virtual_edges(conn, root_tag_id, symmetric)
    children: list[int] = []
    for edge in edges:
        if int(edge["src"]) == node_tag_id:
            dst = int(edge["dst"])
            if dst != node_tag_id and dst not in children:
                children.append(dst)
    child_map = _tag_rows(conn, children)
    child_rows = [child_map[c] for c in children if c in child_map]
    return {
        "tag": tag,
        "symmetric": symmetric,
        "files": _virtual_files(conn, node_tag_id),
        "children": child_rows,
    }


def basic_search(conn: psycopg.Connection[Any], q: str, limit: int = 200) -> dict[str, Any]:
    needle = f"%{q.strip()}%"
    files = db.rows(
        conn,
        """
        select f.file_id, f.original_name, f.rel_path, f.root_key, f.mime
        from category.file f
        where f.original_name ilike %s or f.rel_path ilike %s
        order by lower(coalesce(f.original_name, f.rel_path))
        limit %s
        """,
        (needle, needle, limit),
    )
    tags_name = db.rows(
        conn,
        """
        select tag_id, tag_name, tag_info from category.tag
        where tag_name ilike %s
        order by lower(tag_name)
        limit %s
        """,
        (needle, limit),
    )
    tags_info = db.rows(
        conn,
        """
        select tag_id, tag_name, tag_info from category.tag
        where coalesce(tag_info, '') ilike %s
        order by lower(tag_name)
        limit %s
        """,
        (needle, limit),
    )
    seen: set[int] = set()
    tags: list[dict[str, Any]] = []
    for row in [*tags_name, *tags_info]:
        tag_id = int(row["tag_id"])
        if tag_id in seen:
            continue
        seen.add(tag_id)
        tags.append(row)
    return {"files": files, "tags": tags, "tags_name": tags_name, "tags_info": tags_info}


def relation_search(
    conn: psycopg.Connection[Any],
    q: str,
    positions: set[str],
) -> list[dict[str, Any]]:
    needle = f"%{q.strip()}%"
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int]] = set()

    def add(kind: str, ident: int, name: str, position: str, detail: str = "") -> None:
        key = (position, kind, ident)
        if key in seen:
            return
        seen.add(key)
        out.append({"kind": kind, "id": ident, "name": name, "position": position, "detail": detail})

    if "file_tag" in positions:
        rows = db.rows(
            conn,
            """
            select f.file_id, f.original_name, f.rel_path, t.tag_id, t.tag_name, t.tag_info
            from category.file_tag ft
            join category.file f on f.file_id = ft.file_id
            join category.tag t on t.tag_id = ft.tag_id
            where f.original_name ilike %s or f.rel_path ilike %s
               or t.tag_name ilike %s or coalesce(t.tag_info, '') ilike %s
            limit 300
            """,
            (needle, needle, needle, needle),
        )
        for row in rows:
            add("file", row["file_id"], row["original_name"] or row["rel_path"], "file_tag", f"标签：{row['tag_name']}")
            add("tag", row["tag_id"], row["tag_name"], "file_tag", f"文件：{row['original_name'] or row['rel_path']}")

    if "file_file_tag" in positions:
        rows = db.rows(
            conn,
            """
            select r.rel as rel_id, rt.tag_name as rel_name,
                   a.file_id as a_id, coalesce(a.original_name, a.rel_path) as a_name,
                   b.file_id as b_id, coalesce(b.original_name, b.rel_path) as b_name
            from category.file_rel r
            join category.tag rt on rt.tag_id = r.rel
            join category.file a on a.file_id = r.src
            join category.file b on b.file_id = r.dst
            where a.original_name ilike %s or a.rel_path ilike %s
               or b.original_name ilike %s or b.rel_path ilike %s
               or rt.tag_name ilike %s or coalesce(rt.tag_info, '') ilike %s
            limit 300
            """,
            (needle, needle, needle, needle, needle, needle),
        )
        for row in rows:
            detail = f"{row['rel_name']}：{row['a_name']} → {row['b_name']}"
            add("file", row["a_id"], row["a_name"], "file_file_tag", detail)
            add("file", row["b_id"], row["b_name"], "file_file_tag", detail)

    if "tag_tag_tag" in positions:
        rows = db.rows(
            conn,
            """
            select r.rel as rel_id, rt.tag_name as rel_name,
                   a.tag_id as a_id, a.tag_name as a_name,
                   b.tag_id as b_id, b.tag_name as b_name
            from category.tag_rel r
            join category.tag rt on rt.tag_id = r.rel
            join category.tag a on a.tag_id = r.src
            join category.tag b on b.tag_id = r.dst
            where a.tag_name ilike %s or b.tag_name ilike %s
               or rt.tag_name ilike %s or coalesce(rt.tag_info, '') ilike %s
               or coalesce(a.tag_info, '') ilike %s or coalesce(b.tag_info, '') ilike %s
            limit 300
            """,
            (needle, needle, needle, needle, needle, needle),
        )
        for row in rows:
            detail = f"{row['rel_name']}：{row['a_name']} → {row['b_name']}"
            add("tag", row["a_id"], row["a_name"], "tag_tag_tag", detail)
            add("tag", row["b_id"], row["b_name"], "tag_tag_tag", detail)
    return out


def rename_impact(conn: psycopg.Connection[Any], kind: str, entity_id: int) -> dict[str, int]:
    """改名会影响多少行引用；只统计显示该名字的关系行。"""
    def count(sql: str) -> int:
        return int(db.scalar(conn, sql, (entity_id,)) or 0)

    if kind == "file":
        return {
            "file_tag": count("select count(*) from category.file_tag where file_id = %s"),
            "file_rel_out": count("select count(*) from category.file_rel where src = %s"),
            "file_rel_in": count("select count(*) from category.file_rel where dst = %s"),
        }
    return {
        "file_tag": count("select count(*) from category.file_tag where tag_id = %s"),
        "tag_rel_out": count("select count(*) from category.tag_rel where src = %s"),
        "tag_rel_in": count("select count(*) from category.tag_rel where dst = %s"),
        "tag_rel_rel": count("select count(*) from category.tag_rel where rel = %s"),
        "file_rel_rel": count("select count(*) from category.file_rel where rel = %s"),
    }


def library_counts(conn: psycopg.Connection[Any]) -> dict[str, int]:
    """Return the size of the current library for destructive-operation hints."""
    files = int(db.scalar(conn, "select count(*) from category.file") or 0)
    tags = int(db.scalar(conn, "select count(*) from category.tag") or 0)
    relations = int(
        db.scalar(
            conn,
            """
            select (select count(*) from category.file_rel)
                 + (select count(*) from category.tag_rel)
            """,
        )
        or 0
    )
    return {"files": files, "tags": tags, "relations": relations}
