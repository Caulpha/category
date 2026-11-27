#!/usr/bin/env python3
"""Focused tests for the shared write actions.

Uses CATEGORY_TEST_DSN (default: local cat_test) and removes every row it
creates.  These are deliberately integration tests: the actions' contract is
SQL-level cascade behavior, not an in-memory fake.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from category_app import actions, db, service  # noqa: E402

dsn = os.environ.get(
    "CATEGORY_TEST_DSN",
    "postgresql://caulpha:category@127.0.0.1:5432/cat_test",
)
suffix = f"{os.getpid()}-{time.time_ns()}"
created: list[int] = []
created_files: list[int] = []
with db.connect(dsn) as conn:
    try:
        with conn.transaction():
            tag_id = actions.create_tag(conn, f"test-delete-{suffix}")
            created.append(tag_id)
            actions.delete_tag(conn, tag_id)
            created.remove(tag_id)
            assert db.one(conn, "select 1 from category.tag where tag_id = %s", (tag_id,)) is None

            root = actions.create_tag(conn, f"test-root-{suffix}")
            child = actions.create_tag(conn, f"test-child-{suffix}")
            rel = actions.create_relation_tag(conn, f"test-rel-{suffix}")
            created.extend([root, child, rel])
            actions.add_tag_edge(conn, root, child, rel)
            assert db.scalar(
                conn,
                "select count(*) from category.tag_rel where src = %s and dst = %s and rel = %s",
                (root, child, rel),
            ) == 1
            actions.remove_tag_edge(conn, root, child, rel)
            assert db.scalar(
                conn,
                "select count(*) from category.tag_rel where src = %s and dst = %s and rel = %s",
                (root, child, rel),
            ) == 0

            actions.add_tag_edge(conn, root, child, rel)
            actions.clear_tag_relations(conn, root)
            assert db.scalar(
                conn,
                "select count(*) from category.tag_rel where src = %s or dst = %s",
                (root, root),
            ) == 0

            file_row = db.one(
                conn,
                """
                insert into category.file (root_key, rel_path, original_name)
                values (%s, %s, %s) returning file_id
                """,
                ("/tmp", f"test-actions-{suffix}.md", f"test-actions-{suffix}.md"),
            )
            assert file_row is not None
            file_id = int(file_row["file_id"])
            created_files.append(file_id)
            actions.add_tag_to_file(conn, file_id, child)
            assert db.scalar(
                conn,
                "select count(*) from category.file_tag where file_id = %s",
                (file_id,),
            ) == 1
            actions.clear_tag_relations(conn, child)
            assert db.scalar(
                conn,
                "select count(*) from category.file_tag where tag_id = %s",
                (child,),
            ) == 0
            actions.add_tag_to_file(conn, file_id, child)
            actions.clear_file_relations(conn, file_id)
            assert db.scalar(
                conn,
                "select count(*) from category.file_tag where file_id = %s",
                (file_id,),
            ) == 0

            other_files = []
            for label in ("dst", "src"):
                row = db.one(
                    conn,
                    """
                    insert into category.file (root_key, rel_path, original_name)
                    values (%s, %s, %s) returning file_id
                    """,
                    ("/tmp", f"test-graph-{label}-{suffix}.md", f"test-graph-{label}-{suffix}.md"),
                )
                assert row is not None
                other_files.append(int(row["file_id"]))
            created_files.extend(other_files)
            actions.add_file_edge(conn, file_id, other_files[0], rel)
            actions.add_file_edge(conn, other_files[1], file_id, rel)

            out = service.file_graph(conn, file_id, "out")
            incoming = service.file_graph(conn, file_id, "in")
            both = service.file_graph(conn, file_id, "both")
            assert [edge["src"] for edge in out["edges"]] == [f"f{file_id}"]
            assert [edge["dst"] for edge in incoming["edges"]] == [f"f{file_id}"]
            assert len(both["edges"]) == 2
            assert all(node["kind"] == "file" for node in both["nodes"])
            assert out["title"].startswith("作为源：")
            assert incoming["title"].startswith("作为靶：")
    finally:
        if created_files:
            with conn.transaction():
                for file_id in created_files:
                    actions.unregister_file(conn, file_id)
        if created:
            with conn.transaction():
                for tag_id in created:
                    actions.delete_tag(conn, tag_id)

print("actions ok")
