#!/usr/bin/env python3
"""Tests for versioned schema migrations.

The integration part uses CATEGORY_TEST_DSN (default: the local cat_test
database) and is intentionally idempotent: migration 001 is safe to re-run.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from category_app import db, migrate  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    directory = Path(tmp)
    (directory / "002_second.sql").write_text("select 2;\n")
    (directory / "001_first.sql").write_text("select 1;\n")
    found = migrate.discover(directory)
    assert [m.version for m in found] == ["001", "002"], found
    assert found[0].checksum != found[1].checksum

    (directory / "003_bad.sql").write_text("select 3;\n")
    (directory / "003_dup.sql").write_text("select 3;\n")
    try:
        migrate.discover(directory)
        raise AssertionError("duplicate version should fail")
    except migrate.MigrationError:
        pass

dsn = os.environ.get(
    "CATEGORY_TEST_DSN",
    "postgresql://caulpha:category@127.0.0.1:5432/cat_test",
)
expected = {m.version for m in migrate.discover()}
with db.connect(dsn) as conn:
    applied = migrate.apply_migrations(conn)
    # Earlier migrations may already be applied on a developer database.
    assert not set(applied) - expected, applied
    state = migrate.status(conn)
    assert expected <= set(state["applied"]), state
    assert not state["pending"], state
    assert migrate.apply_migrations(conn) == []

    # Editing an already-applied migration must be rejected, not silently rerun.
    with tempfile.TemporaryDirectory() as tmp:
        changed = Path(tmp) / "001_initial.sql"
        changed.write_text("select 'changed';\n")
        try:
            migrate.apply_migrations(conn, Path(tmp))
            raise AssertionError("changed applied migration should fail")
        except migrate.MigrationError:
            pass

print("migrations ok")
