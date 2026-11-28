"""Pure validation tests for write actions.

The SQL-facing action tests live in tools/test_actions.py and need a database.
These tests pin the checks that must happen before any SQL is sent, so a UI
change cannot accidentally bypass an invariant just because it opened its own
transaction.
"""

from __future__ import annotations

import pytest

from category_app import actions


class _FakeConn:
    pass


def test_create_tag_rejects_blank_name() -> None:
    with pytest.raises(actions.ActionError):
        actions.create_tag(_FakeConn(), "   ")


def test_rename_tag_rejects_blank_name() -> None:
    with pytest.raises(actions.ActionError):
        actions.rename_tag(_FakeConn(), 1, "\n")


def test_create_file_record_rejects_blank_name() -> None:
    with pytest.raises(actions.ActionError):
        actions.create_file_record(
            _FakeConn(), root_key="/tmp", rel_path="a.md", original_name="  "
        )


def test_create_file_record_rejects_duplicate_name(monkeypatch) -> None:
    monkeypatch.setattr(actions.db, "one", lambda *_args, **_kwargs: {"file_id": 2})
    with pytest.raises(actions.ActionError, match="已被占用"):
        actions.create_file_record(
            _FakeConn(), root_key="/tmp", rel_path="a.md", original_name="a.md"
        )


def test_rename_file_record_rejects_duplicate_name(monkeypatch) -> None:
    monkeypatch.setattr(actions.db, "one", lambda *_args, **_kwargs: {"file_id": 2})
    with pytest.raises(actions.ActionError, match="已被占用"):
        actions.rename_file_record(_FakeConn(), 1, "a.md")


def test_file_edge_rejects_self_loop() -> None:
    with pytest.raises(actions.ActionError):
        actions.add_file_edge(_FakeConn(), 7, 7, 3)


def test_tag_edge_rejects_self_loop() -> None:
    with pytest.raises(actions.ActionError):
        actions.add_tag_edge(_FakeConn(), 7, 7, 3)
