"""Architecture guard: write transactions have one owner."""

from __future__ import annotations

import ast
import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "category_app"
OWNERS = {"writes.py", "migrate.py"}
# operations.py owns multi-table maintenance (clear/renumber) in one transaction.
WRITE_SQL_OWNERS = {"actions.py", "service.py", "migrate.py", "writes.py", "operations.py"}
WRITE_SQL = re.compile(
    r"\b(insert\s+into|update\s+category\.|delete\s+from|truncate\s+category\.)",
    re.IGNORECASE,
)


def _transaction_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "transaction"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "conn"
    ]


def test_ui_does_not_open_raw_write_transactions() -> None:
    offenders = {
        path.name: _transaction_calls(path)
        for path in sorted(PACKAGE.glob("*.py"))
        if path.name not in OWNERS and _transaction_calls(path)
    }
    assert not offenders, (
        "UI code must use writes.transaction() instead of opening its own "
        f"transaction: {offenders}"
    )


def test_write_gateway_exists() -> None:
    module = ast.parse((PACKAGE / "writes.py").read_text(encoding="utf-8"))
    functions = {
        node.name
        for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "transaction" in functions


def test_ui_does_not_embed_write_sql() -> None:
    offenders = {}
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name in WRITE_SQL_OWNERS:
            continue
        matches = WRITE_SQL.findall(path.read_text(encoding="utf-8"))
        if matches:
            offenders[path.name] = sorted(set(match.lower() for match in matches))
    assert not offenders, f"write SQL belongs in actions/service: {offenders}"


class _FakeConnection:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def __enter__(self):
        self.events.append("connect")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.events.append("close")
        return False

    def transaction(self):
        events = self.events

        class _Transaction:
            def __enter__(self):
                events.append("begin")
                return self

            def __exit__(self, exc_type, exc, tb):
                events.append("rollback" if exc_type else "commit")
                return False

        return _Transaction()


def test_write_gateway_opens_one_commit_scope(monkeypatch) -> None:
    from category_app import writes

    events: list[str] = []
    monkeypatch.setattr(writes.db, "connect", lambda: _FakeConnection(events))
    with writes.transaction() as conn:
        assert isinstance(conn, _FakeConnection)
    assert events == ["connect", "begin", "commit", "close"]


def test_write_gateway_rolls_back_on_error(monkeypatch) -> None:
    from category_app import writes

    events: list[str] = []
    monkeypatch.setattr(writes.db, "connect", lambda: _FakeConnection(events))
    try:
        with writes.transaction():
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert events == ["connect", "begin", "rollback", "close"]
