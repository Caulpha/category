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

from category_app import actions, db  # noqa: E402

dsn = os.environ.get(
    "CATEGORY_TEST_DSN",
    "postgresql://caulpha:category@127.0.0.1:5432/cat_test",
)
suffix = f"{os.getpid()}-{time.time_ns()}"
created: list[int] = []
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
    finally:
        if created:
            with conn.transaction():
                for tag_id in created:
                    actions.delete_tag(conn, tag_id)

print("actions ok")
