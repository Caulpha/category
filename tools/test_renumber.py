#!/usr/bin/env python3
"""Integration check for compacting file/tag ids on the test database."""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from category_app import db, migrate, operations  # noqa: E402

DSN = os.environ.get(
    "CATEGORY_TEST_DSN",
    "postgresql://caulpha:category@127.0.0.1:5432/cat_test",
)
os.environ["CATEGORY_DSN"] = DSN


def cleanup(names: tuple[str, str, str, str], ext: str) -> None:
    with db.connect() as conn:
        conn.execute(
            "delete from category.file_rel where src in "
            "(select file_id from category.file where original_name = any(%s)) or dst in "
            "(select file_id from category.file where original_name = any(%s))",
            (list(names[:2]), list(names[:2])),
        )
        conn.execute(
            "delete from category.file_tag where file_id in "
            "(select file_id from category.file where original_name = any(%s))",
            (list(names[:2]),),
        )
        conn.execute(
            "delete from category.file_map where ext_id = %s",
            (ext,),
        )
        conn.execute(
            "delete from category.file where original_name = any(%s)",
            (list(names[:2]),),
        )
        conn.execute(
            "delete from category.tag_rel where src in (select tag_id from category.tag where tag_name = any(%s)) "
            "or dst in (select tag_id from category.tag where tag_name = any(%s)) "
            "or rel in (select tag_id from category.tag where tag_name = any(%s))",
            (list(names[2:]), list(names[2:]), list(names[2:])),
        )
        conn.execute(
            "delete from category.file_rel where rel in "
            "(select tag_id from category.tag where tag_name = any(%s))",
            (list(names[2:]),),
        )
        conn.execute(
            "delete from category.relation where tag_id in "
            "(select tag_id from category.tag where tag_name = any(%s))",
            (list(names[2:]),),
        )
        conn.execute("delete from category.tag_map where ext_id = %s", (ext,))
        conn.execute(
            "delete from category.tag where tag_name = any(%s)",
            (list(names[2:]),),
        )
        conn.commit()
    operations.renumber_ids(create_safety_backup=False)


def main() -> None:
    token = uuid.uuid4().hex[:10]
    names = (f"renumber-{token}-a.txt", f"renumber-{token}-b.txt", f"tag-A-{token}", f"tag-B-{token}")
    ext = f"renumber-{token}"
    try:
        with db.connect() as conn:
            migrate.apply_migrations(conn)
            base = max(
                int(db.scalar(conn, "select coalesce(max(file_id), 0) from category.file") or 0),
                int(db.scalar(conn, "select coalesce(max(tag_id), 0) from category.tag") or 0),
            ) + 50
            f1, f2, t1, t2 = base + 1, base + 2, base + 1, base + 2
            conn.execute(
                "insert into category.file(file_id, root_key, rel_path, original_name) values "
                "(%s, '/tmp', %s, %s), (%s, '/tmp', %s, %s)",
                (f1, names[0], names[0], f2, names[1], names[1]),
            )
            conn.execute(
                "insert into category.tag(tag_id, tag_name) values (%s, %s), (%s, %s)",
                (t1, names[2], t2, names[3]),
            )
            conn.execute("insert into category.relation(tag_id) values (%s)", (t1,))
            conn.execute(
                "insert into category.file_tag(file_id, tag_id) values (%s, %s), (%s, %s)",
                (f1, t1, f2, t2),
            )
            conn.execute(
                "insert into category.tag_rel(src, dst, rel) values (%s, %s, %s)",
                (t1, t2, t1),
            )
            conn.execute(
                "insert into category.file_rel(src, dst, rel) values (%s, %s, %s)",
                (f1, f2, t1),
            )
            conn.execute(
                "insert into category.tag_map(source, ext_id, tag_id) values ('test', %s, %s)",
                (ext, t1),
            )
            conn.execute(
                "insert into category.file_map(source, ext_id, file_id) values ('test', %s, %s)",
                (ext, f1),
            )
            conn.commit()

        result = operations.renumber_ids(create_safety_backup=False)
        assert result.files >= 2 and result.tags >= 2, result
        with db.connect() as conn:
            files = db.rows(conn, "select file_id, original_name from category.file order by file_id")
            tags = db.rows(conn, "select tag_id, tag_name from category.tag order by tag_id")
            file_ids = [int(r["file_id"]) for r in files]
            tag_ids = [int(r["tag_id"]) for r in tags]
            assert file_ids == list(range(1, len(file_ids) + 1)), file_ids
            assert tag_ids == list(range(1, len(tag_ids) + 1)), tag_ids
            by_file = {r["original_name"]: int(r["file_id"]) for r in files}
            by_tag = {r["tag_name"]: int(r["tag_id"]) for r in tags}
            nf1, nf2 = by_file[names[0]], by_file[names[1]]
            nt1, nt2 = by_tag[names[2]], by_tag[names[3]]
            assert db.one(
                conn,
                "select 1 as ok from category.file_tag where file_id = %s and tag_id = %s",
                (nf1, nt1),
            )
            assert db.one(
                conn,
                "select 1 as ok from category.tag_rel where src = %s and dst = %s and rel = %s",
                (nt1, nt2, nt1),
            )
            assert db.one(
                conn,
                "select 1 as ok from category.file_rel where src = %s and dst = %s and rel = %s",
                (nf1, nf2, nt1),
            )
            assert db.scalar(
                conn, "select tag_id from category.tag_map where ext_id = %s", (ext,)
            ) == nt1
            assert db.scalar(
                conn, "select file_id from category.file_map where ext_id = %s", (ext,)
            ) == nf1
            assert db.scalar(conn, "select count(*) from category.graph_revision") == 0
        print("renumber ok", result.files, result.tags)
    finally:
        cleanup(names, ext)


if __name__ == "__main__":
    main()
