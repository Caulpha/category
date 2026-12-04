"""数据库连接与最小访问层。

所有 SQL 都显式写 ``category.`` 前缀，避免依赖连接的 search_path。
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Any, Iterator, Sequence

import psycopg
from psycopg.rows import dict_row

DEFAULT_DSN = "postgresql://caulpha:category@127.0.0.1:5432/category"


def dsn() -> str:
    """Resolve the DSN without importing GTK.

    Precedence: environment override, user config, development default.
    The config lookup is intentionally lazy so this module stays a small,
    platform-neutral database boundary.
    """
    override = os.environ.get("CATEGORY_DSN")
    if override:
        return override
    try:
        from .config import Config

        configured = Config().database_dsn()
    except Exception:
        configured = ""
    return configured or DEFAULT_DSN


@contextmanager
def connect(dsn_string: str | None = None) -> Iterator[psycopg.Connection[Any]]:
    conn = psycopg.connect(dsn_string or dsn(), row_factory=dict_row)
    try:
        yield conn
    finally:
        conn.close()


def rows(
    conn: psycopg.Connection[Any],
    sql: str,
    params: Sequence[Any] | None = None,
) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        if cur.description is None:
            return []
        return cur.fetchall()


def one(
    conn: psycopg.Connection[Any],
    sql: str,
    params: Sequence[Any] | None = None,
) -> dict[str, Any] | None:
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        if cur.description is None:
            return None
        return cur.fetchone()


def scalar(
    conn: psycopg.Connection[Any],
    sql: str,
    params: Sequence[Any] | None = None,
) -> Any:
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        if cur.description is None:
            return None
        row = cur.fetchone()
        if row is None:
            return None
        return next(iter(row.values()))
