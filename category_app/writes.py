"""The only place UI code may open a write transaction.

`actions` contains the SQL and invariant checks, but it deliberately does not
open transactions: callers provide a connection.  UI modules must not build
that transaction themselves, otherwise commit/rollback policy spreads across
the window.  Use ``with writes.transaction() as conn:`` and pass ``conn`` to
an action.

Read-only queries may still use a short-lived ``db.connect()``; this helper is
for mutations only.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

import psycopg

from . import db


@contextmanager
def transaction() -> Iterator[psycopg.Connection[Any]]:
    """Open a connection and run the body in one commit/rollback scope."""

    with db.connect() as conn:
        with conn.transaction():
            yield conn
