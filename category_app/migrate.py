"""Versioned database migrations.

The application never drops the category schema on upgrade.  Migration files
live in ``migrations/`` and are applied in numeric order; the applied version
and a content checksum are recorded in ``category.schema_migrations``.

Usage::

    python -m category_app.migrate
    python -m category_app.migrate --status
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

from . import db

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
MIGRATION_RE = re.compile(r"^(?P<version>\d{3,})_.+\.sql$")
LOCK_NAME = "category.schema_migrations"


class MigrationError(RuntimeError):
    """A migration file is missing, duplicated or has changed after apply."""


@dataclass(frozen=True)
class Migration:
    version: str
    path: Path
    checksum: str
    sql: str


def discover(migrations_dir: Path | str = MIGRATIONS_DIR) -> list[Migration]:
    """Return migration files in version order, validating names/checksums."""
    directory = Path(migrations_dir)
    if not directory.is_dir():
        raise MigrationError(f"迁移目录不存在：{directory}")
    migrations: list[Migration] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.sql")):
        match = MIGRATION_RE.match(path.name)
        if match is None:
            raise MigrationError(f"迁移文件名必须为 NNN_name.sql：{path.name}")
        version = match.group("version")
        if version in seen:
            raise MigrationError(f"重复的迁移版本：{version}")
        seen.add(version)
        sql = path.read_text(encoding="utf-8")
        migrations.append(
            Migration(
                version=version,
                path=path,
                checksum=hashlib.sha256(sql.encode("utf-8")).hexdigest(),
                sql=sql,
            )
        )
    if not migrations:
        raise MigrationError(f"没有迁移文件：{directory}")
    return migrations


def _ensure_table(conn: psycopg.Connection) -> None:
    conn.execute("CREATE SCHEMA IF NOT EXISTS category")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS category.schema_migrations (
            version    TEXT PRIMARY KEY,
            checksum   TEXT NOT NULL,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def applied_migrations(conn: psycopg.Connection) -> dict[str, str]:
    rows = conn.execute(
        "SELECT version, checksum FROM category.schema_migrations"
    ).fetchall()
    return {str(row["version"]): str(row["checksum"]) for row in rows}


def apply_migrations(
    conn: psycopg.Connection,
    migrations_dir: Path | str = MIGRATIONS_DIR,
) -> list[str]:
    """Apply pending migrations atomically; return newly applied versions.

    A transaction-scoped advisory lock serializes concurrent application
    starts.  The whole pending set is one transaction: a failure leaves the
    database exactly as it was, and ``schema_migrations`` never records a
    version whose SQL did not commit.
    """
    migrations = discover(migrations_dir)
    applied: list[str] = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (LOCK_NAME,))
        _ensure_table(conn)
        known = applied_migrations(conn)
        for migration in migrations:
            previous = known.get(migration.version)
            if previous is not None:
                if previous != migration.checksum:
                    raise MigrationError(
                        f"迁移 {migration.version} 在应用后被修改；"
                        "请新增迁移而不是改旧文件"
                    )
                continue
            conn.execute(migration.sql)
            conn.execute(
                """
                INSERT INTO category.schema_migrations (version, checksum)
                VALUES (%s, %s)
                """,
                (migration.version, migration.checksum),
            )
            applied.append(migration.version)
    return applied


def status(conn: psycopg.Connection, migrations_dir: Path | str = MIGRATIONS_DIR) -> dict[str, object]:
    """Return applied/pending versions without changing the schema."""
    migrations = discover(migrations_dir)
    try:
        known = applied_migrations(conn)
    except psycopg.errors.UndefinedTable:
        conn.rollback()
        known = {}
    return {
        "applied": [m.version for m in migrations if m.version in known],
        "pending": [m.version for m in migrations if m.version not in known],
        "known": known,
        "all": [m.version for m in migrations],
    }

def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply category database migrations")
    parser.add_argument("--dsn", default=None, help="PostgreSQL DSN (default: CATEGORY_DSN)")
    parser.add_argument("--status", action="store_true", help="show status without applying")
    args = parser.parse_args(argv)
    try:
        with db.connect(args.dsn) as conn:
            if args.status:
                result = status(conn)
                print("applied:", ", ".join(result["applied"]) or "(none)")
                print("pending:", ", ".join(result["pending"]) or "(none)")
                return 0
            applied = apply_migrations(conn)
            print("applied:", ", ".join(applied) or "(none)")
            return 0
    except Exception as exc:
        print(f"category migrate: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_main())
