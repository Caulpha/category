"""只读服务层：页面需要的数据一次组装好，界面不写 SQL。

写入函数之后再补；当前先覆盖 M1 的读取路径。
"""

from __future__ import annotations

from typing import Any

import psycopg

from . import db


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


def get_tag(conn: psycopg.Connection[Any], tag_id: int) -> dict[str, Any] | None:
    return db.one(
        conn,
        """
        select t.tag_id, t.tag_name, t.tag_info,
               coalesce(r.transitive, false) as transitive,
               coalesce(r.reflexive, false) as reflexive,
               coalesce(r.is_symmetric, false) as is_symmetric,
               coalesce(r.is_belong, false) as is_belong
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
                   f.rel_path as other_path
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
                   f.rel_path as other_path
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
    }
