"""The high-level operations own the transaction and the write order."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from category_app import actions, operations


class Recorder:
    def __init__(self) -> None:
        self.entered = 0
        self.exited = 0
        self.conn = object()

    @contextmanager
    def transaction(self):
        self.entered += 1
        try:
            yield self.conn
        finally:
            self.exited += 1


def test_register_file_creates_tags_and_record_in_one_transaction(monkeypatch):
    recorder = Recorder()
    created: dict[str, object] = {}
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.actions, "find_tag_by_name", lambda *_: None)
    monkeypatch.setattr(operations.actions, "create_tag", lambda _conn, name: {"a": 7, "b": 8}[name])

    def fake_create(conn, **kwargs):
        created.update(kwargs)
        created["conn"] = conn
        return 42

    monkeypatch.setattr(operations.actions, "create_file_record", fake_create)

    result = operations.register_file(
        root_key="/tmp",
        rel_path="a.md",
        original_name=" a.md ",
        tag_names=["a", "b", "a"],
    )

    assert result == 42
    assert recorder.entered == recorder.exited == 1
    assert created["conn"] is recorder.conn
    assert created["original_name"] == "a.md"
    assert created["tag_ids"] == [7, 8]


def test_register_file_rejects_blank_name_before_opening_transaction(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    with pytest.raises(actions.ActionError):
        operations.register_file(root_key="/tmp", rel_path=".md", original_name="  ")
    assert recorder.entered == 0


def test_unregister_files_deduplicates_and_uses_one_transaction(monkeypatch):
    recorder = Recorder()
    removed: list[int] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.actions, "unregister_file", lambda _conn, file_id: removed.append(file_id))

    operations.unregister_files([3, 3, 5])

    assert removed == [3, 5]
    assert recorder.entered == recorder.exited == 1


def test_unregister_trees_uses_one_transaction(monkeypatch):
    recorder = Recorder()
    calls: list[tuple[object, str, str]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)

    def fake_unregister(conn, root, rel):
        calls.append((conn, str(root), str(rel)))
        return [len(calls)]

    monkeypatch.setattr(operations.actions, "unregister_tree_records", fake_unregister)

    assert operations.unregister_trees([("/r", "a"), ("/r", "b")]) == [1, 2]
    assert calls == [(recorder.conn, "/r", "a"), (recorder.conn, "/r", "b")]
    assert recorder.entered == recorder.exited == 1


def test_move_tree_rejects_empty_path_before_transaction(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    with pytest.raises(actions.ActionError):
        operations.move_tree("/r", "", "new")
    assert recorder.entered == 0


def test_rename_tag_validates_before_opening_transaction(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    with pytest.raises(actions.ActionError):
        operations.rename_tag(1, "  ")
    assert recorder.entered == 0


def test_delete_tags_batches_one_transaction(monkeypatch):
    recorder = Recorder()
    deleted: list[int] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.actions, "delete_tag", lambda _conn, tag_id: deleted.append(tag_id))

    operations.delete_tags([4, 4, 9])

    assert deleted == [4, 9]
    assert recorder.entered == recorder.exited == 1


def test_convert_file_moves_tags_relations_and_source(monkeypatch, tmp_path):
    recorder = Recorder()
    source = tmp_path / "note.md"
    source.write_text("hello", encoding="utf-8")
    target = tmp_path / "note.multae"
    created: dict[str, object] = {}
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.multae,
        "write_v1_document",
        lambda path, _text, _media, **_kwargs: path.write_text("MULTAE", encoding="utf-8"),
    )
    monkeypatch.setattr(
        operations.service,
        "file_page",
        lambda _conn, _file_id: {"tags": [{"tag_id": 9}]},
    )
    monkeypatch.setattr(
        operations.actions,
        "create_file_record",
        lambda _conn, **kwargs: created.update(kwargs) or 55,
    )
    monkeypatch.setattr(
        operations.actions,
        "copy_file_relations",
        lambda _conn, old, new: calls.append(("copy", (old, new))),
    )
    monkeypatch.setattr(
        operations.actions,
        "unregister_file",
        lambda _conn, old: calls.append(("unregister", old)),
    )

    result = operations.convert_file(
        old_file_id=1,
        source=source,
        target=target,
        root_key=tmp_path,
        rel_path="note.multae",
        original_name="note.multae",
        text="hello",
        keep_original=False,
    )

    assert result == 55
    assert created["tag_ids"] == [9]
    assert calls == [("copy", (1, 55)), ("unregister", 1)]
    assert not source.exists()
    assert target.exists()
    assert recorder.entered == recorder.exited == 1


def test_convert_file_removes_target_when_transaction_fails(monkeypatch, tmp_path):
    target = tmp_path / "note.multae"
    monkeypatch.setattr(
        operations.multae,
        "write_v1_document",
        lambda path, _text, _media, **_kwargs: path.write_text("MULTAE", encoding="utf-8"),
    )

    @contextmanager
    def failing_transaction():
        raise RuntimeError("database is down")
        yield  # pragma: no cover

    monkeypatch.setattr(operations.writes, "transaction", failing_transaction)
    with pytest.raises(RuntimeError):
        operations.convert_file(
            old_file_id=None,
            source=tmp_path / "note.md",
            target=target,
            root_key=tmp_path,
            rel_path="note.multae",
            original_name="note.multae",
            text="hello",
            keep_original=True,
        )
    assert not target.exists()


def test_virtual_move_dispatches_copy_in_one_transaction(monkeypatch):
    recorder = Recorder()
    calls: list[tuple[str, int, int, int]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions,
        "virtual_copy_node",
        lambda _conn, root, node, parent: calls.append(("copy", root, node, parent)) or 3,
    )
    monkeypatch.setattr(
        operations.actions,
        "virtual_move_node",
        lambda _conn, root, node, parent: calls.append(("move", root, node, parent)) or 3,
    )

    assert operations.virtual_move_node(1, 2, 3, copy=True) == 3
    assert calls == [("copy", 1, 2, 3)]
    assert recorder.entered == recorder.exited == 1


def test_add_virtual_child_creates_tag_and_edge(monkeypatch):
    recorder = Recorder()
    events: list[tuple[str, object]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.actions, "find_tag_by_name", lambda *_args: None)
    monkeypatch.setattr(operations.actions, "create_tag", lambda _conn, name: events.append(("tag", name)) or 4)
    monkeypatch.setattr(operations.actions, "ensure_relation", lambda _conn, root: events.append(("root", root)))
    monkeypatch.setattr(
        operations.actions,
        "add_tag_edge",
        lambda _conn, parent, tag_id, root: events.append(("edge", (parent, tag_id, root))),
    )

    assert operations.add_virtual_child(1, 2, "child") == 4
    assert events == [("tag", "child"), ("root", 1), ("edge", (2, 4, 1))]
