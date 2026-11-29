"""在一次性库上造数并测主要读取路径的耗时。"""
from __future__ import annotations

import os
import random
import time

from category_app import db, service


def timed(label, fn, repeat=5):
    best = None
    for _ in range(repeat):
        start = time.perf_counter()
        result = fn()
        elapsed = (time.perf_counter() - start) * 1000
        best = elapsed if best is None else min(best, elapsed)
    print(f"{label:<28} {best:8.2f} ms")
    return result


def main() -> int:
    tags = int(os.environ.get("PERF_TAGS", "5000"))
    files = int(os.environ.get("PERF_FILES", "2000"))
    with db.connect() as conn, conn.transaction():
        db.rows(conn, "delete from category.file_tag")
        db.rows(conn, "delete from category.tag_rel")
        db.rows(conn, "delete from category.file_rel")
        db.rows(conn, "delete from category.file")
        db.rows(conn, "delete from category.tag")
        db.rows(
            conn,
            "insert into category.tag (tag_name, tag_info) select 'tag-' || g, 'info ' || g from generate_series(1, %s) g",
            (tags,),
        )
        db.rows(
            conn,
            """
            insert into category.file (mime, root_key, rel_path, original_name)
            select 'text/markdown', '/tmp/perf', 'f' || g || '.md', 'f' || g || '.md'
            from generate_series(1, %s) g
            """,
            (files,),
        )
        db.rows(
            conn,
            """
            insert into category.file_tag (file_id, tag_id)
            select f.file_id, t.tag_id
            from category.file f
            join category.tag t on (f.file_id + t.tag_id) %% 7 = 0
            """,
        )
        db.rows(
            conn,
            "insert into category.relation (tag_id) select tag_id from category.tag where tag_id %% 10 = 0",
        )
        db.rows(
            conn,
            """
            insert into category.tag_rel (src, dst, rel)
            select s.tag_id, d.tag_id, s.tag_id
            from category.tag s
            join category.relation r on r.tag_id = s.tag_id
            join category.tag d on d.tag_id = s.tag_id + 1
            """,
        )
        row = db.one(conn, "select count(*) as n from category.file_tag")
        print(f"seed: tags={tags} files={files} file_tags={row['n']}")

    with db.connect() as conn:
        timed("list_tags", lambda: service.list_tags(conn))
        timed("basic_search('tag-1')", lambda: service.basic_search(conn, "tag-1"))
        timed("basic_search('f19')", lambda: service.basic_search(conn, "f19"))
        ids = [int(r["file_id"]) for r in db.rows(conn, "select file_id from category.file order by file_id limit 20")]
        random.shuffle(ids)
        timed("file_page x20", lambda: [service.file_page(conn, i) for i in ids])
        timed("relation_search(file_tag)", lambda: service.relation_search(conn, "tag-1", {"file_tag"}))
        timed("virtual_root", lambda: service.virtual_root(conn, 1))
        timed("list_dir(managed)", lambda: service.list_dir(conn, str(service.MANAGED_ROOT), roots=[service.MANAGED_ROOT]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
