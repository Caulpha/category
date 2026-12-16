"""The high-level operations own the transaction and the write order."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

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


def test_find_or_create_tag_reuses_existing_without_creating(monkeypatch):
    recorder = Recorder()
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions,
        "find_tag_by_name",
        lambda _conn, name: {"tag_id": 9, "tag_name": name},
    )
    monkeypatch.setattr(
        operations.actions,
        "create_tag",
        lambda *_args, **_kwargs: pytest.fail("must not create an existing tag"),
    )

    assert operations.find_or_create_tag("  method  ") == 9
    assert recorder.entered == recorder.exited == 1


def test_add_file_tag_named_creates_and_links_in_one_transaction(monkeypatch):
    recorder = Recorder()
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.actions, "find_tag_by_name", lambda *_args: None)
    monkeypatch.setattr(
        operations.actions,
        "create_tag",
        lambda _conn, name: calls.append(("tag", name)) or 11,
    )
    monkeypatch.setattr(
        operations.actions,
        "add_tag_to_file",
        lambda _conn, file_id, tag_id: calls.append(("link", (file_id, tag_id))),
    )

    assert operations.add_file_tag_named(3, "  new tag  ") == (11, True)
    assert calls == [("tag", "new tag"), ("link", (3, 11))]
    assert recorder.entered == recorder.exited == 1


def test_add_file_tag_named_reuses_an_existing_tag(monkeypatch):
    recorder = Recorder()
    linked: list[tuple[int, int]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions,
        "find_tag_by_name",
        lambda _conn, name: {"tag_id": 9, "tag_name": name},
    )
    monkeypatch.setattr(
        operations.actions,
        "create_tag",
        lambda *_args, **_kwargs: pytest.fail("must not create an existing tag"),
    )
    monkeypatch.setattr(
        operations.actions,
        "add_tag_to_file",
        lambda _conn, file_id, tag_id: linked.append((file_id, tag_id)),
    )

    assert operations.add_file_tag_named(3, "method") == (9, False)
    assert linked == [(3, 9)]
    assert recorder.entered == recorder.exited == 1


def test_find_or_create_relation_tag_uses_flags(monkeypatch):
    recorder = Recorder()
    seen: dict[str, object] = {}
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.actions, "find_tag_by_name", lambda *_args: None)

    def create_relation(conn, name, **kwargs):
        seen.update({"conn": conn, "name": name, "kwargs": kwargs})
        return 12

    monkeypatch.setattr(operations.actions, "create_relation_tag", create_relation)

    tag_id = operations.find_or_create_tag(
        "is-a", transitive=True, reflexive=False, is_symmetric=False, info="note"
    )
    assert tag_id == 12
    assert seen["conn"] is recorder.conn
    assert seen["kwargs"] == {
        "transitive": True,
        "reflexive": False,
        "is_symmetric": False,
        "info": "note",
    }


def test_relation_operations_ensure_relation_before_edge(monkeypatch):
    recorder = Recorder()
    events: list[tuple[str, tuple[int, ...]]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions, "ensure_relation", lambda _conn, rel: events.append(("rel", (rel,)))
    )
    monkeypatch.setattr(
        operations.actions,
        "add_file_edge",
        lambda _conn, src, dst, rel: events.append(("file", (src, dst, rel))),
    )
    monkeypatch.setattr(
        operations.actions,
        "add_tag_edge",
        lambda _conn, src, dst, rel: events.append(("tag", (src, dst, rel))),
    )

    operations.add_file_relation(1, 2, 3)
    operations.add_tag_relation(4, 5, 6)
    assert events == [("rel", (3,)), ("file", (1, 2, 3)), ("rel", (6,)), ("tag", (4, 5, 6))]
    assert recorder.entered == recorder.exited == 2


def test_clear_relations_deduplicates_targets(monkeypatch):
    recorder = Recorder()
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions, "clear_file_relations", lambda _conn, file_id: calls.append(("file", file_id))
    )
    monkeypatch.setattr(
        operations.actions, "clear_tag_relations", lambda _conn, tag_id: calls.append(("tag", tag_id))
    )

    operations.clear_relations(file_ids=[1, 1, 2], tag_ids=[3, 3])
    assert calls == [("file", 1), ("file", 2), ("tag", 3)]
    assert recorder.entered == recorder.exited == 1


def test_move_file_renames_and_relocates_in_one_transaction(monkeypatch):
    recorder = Recorder()
    events: list[tuple[str, object]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions, "rename_file_record", lambda _conn, fid, name: events.append(("name", (fid, name)))
    )
    monkeypatch.setattr(
        operations.actions,
        "update_file_path",
        lambda _conn, fid, **kwargs: events.append(("path", (fid, kwargs))),
    )

    operations.move_file(7, new_name=" b.md ", root_key="/root", rel_path="sub/b.md")
    assert events == [
        ("name", (7, "b.md")),
        ("path", (7, {"root_key": "/root", "rel_path": "sub/b.md"})),
    ]
    assert recorder.entered == recorder.exited == 1


def test_relocate_directory_rewrites_only_managed_prefix(monkeypatch):
    recorder = Recorder()
    rows = [
        {"file_id": 1, "rel_path": "old/a.md"},
        {"file_id": 2, "rel_path": "old/sub/b.md"},
        {"file_id": 3, "rel_path": "older/c.md"},
    ]
    updates: list[tuple[int, str, str]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.db, "rows", lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(
        operations.actions,
        "update_file_path",
        lambda _conn, fid, *, root_key, rel_path: updates.append((fid, root_key, rel_path)),
    )

    moved = operations.relocate_directory(
        old_root="/old-root", old_rel="old", new_root="/new-root", new_rel="new/place"
    )
    assert moved == 2
    assert updates == [
        (1, "/new-root", "new/place/a.md"),
        (2, "/new-root", "new/place/sub/b.md"),
    ]
    assert recorder.entered == recorder.exited == 1


def test_copy_file_to_library_copies_and_registers(tmp_path):
    root = tmp_path / "file"
    target = root / "default"
    source = tmp_path / "note.txt"
    source.write_text("hello\n", encoding="utf-8")
    calls: dict[str, object] = {}

    def fake_register(**kwargs):
        calls.update(kwargs)
        return 42

    assert operations.copy_file_to_library(
        source,
        destination_dir=target,
        root_key=root,
        register=fake_register,
    ) == 42
    assert (target / "note.txt").read_text(encoding="utf-8") == "hello\n"
    assert calls == {
        "root_key": root,
        "rel_path": Path("default/note.txt"),
        "original_name": "note.txt",
        "mime": "text/plain",
    }
    assert not list(target.glob(".*.adding"))


def test_copy_file_to_library_removes_copy_when_registration_fails(tmp_path):
    root = tmp_path / "file"
    target = root / "default"
    source = tmp_path / "broken.bin"
    source.write_bytes(b"data")

    def fail(**_kwargs):
        raise RuntimeError("database down")

    with pytest.raises(RuntimeError, match="database down"):
        operations.copy_file_to_library(
            source,
            destination_dir=target,
            root_key=root,
            register=fail,
        )

    assert not (target / "broken.bin").exists()
    assert not list(target.glob(".*.adding"))


def test_copy_file_to_library_rejects_an_existing_name(tmp_path):
    root = tmp_path / "file"
    target = root / "default"
    target.mkdir(parents=True)
    existing = target / "note.txt"
    existing.write_text("old\n", encoding="utf-8")
    source = tmp_path / "note.txt"
    source.write_text("new\n", encoding="utf-8")

    with pytest.raises(actions.ActionError, match="同名"):
        operations.copy_file_to_library(
            source,
            destination_dir=target,
            root_key=root,
            register=lambda **_kwargs: 1,
        )

    assert existing.read_text(encoding="utf-8") == "old\n"
    assert not list(target.glob(".*.adding"))


def test_copy_file_to_library_rejects_a_directory(tmp_path):
    with pytest.raises(actions.ActionError, match="不是文件"):
        operations.copy_file_to_library(tmp_path, destination_dir=tmp_path / "default")


def test_remove_file_relation_uses_one_transaction(monkeypatch):
    recorder = Recorder()
    calls = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions,
        "remove_file_edge",
        lambda conn, src, dst, rel: calls.append((conn, src, dst, rel)),
    )

    operations.remove_file_relation(3, 7, 11)

    assert calls == [(recorder.conn, 3, 7, 11)]
    assert recorder.entered == recorder.exited == 1


def test_remove_tag_relation_uses_one_transaction(monkeypatch):
    recorder = Recorder()
    calls = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions,
        "remove_tag_edge",
        lambda conn, src, dst, rel: calls.append((conn, src, dst, rel)),
    )

    operations.remove_tag_relation(2, 5, 9)

    assert calls == [(recorder.conn, 2, 5, 9)]
    assert recorder.entered == recorder.exited == 1


def test_create_note_file_copies_requested_tags_edges_and_relation(monkeypatch):
    recorder = Recorder()
    calls: dict[str, object] = {}
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.service,
        "file_page",
        lambda _conn, file_id: {"file_id": file_id, "tags": [{"tag_id": 4}]},
    )

    def fake_create(conn, **kwargs):
        calls["create"] = (conn, kwargs)
        return 91

    monkeypatch.setattr(operations.actions, "create_file_record", fake_create)
    monkeypatch.setattr(
        operations.actions,
        "copy_file_relations",
        lambda conn, source_id, note_id: calls.setdefault(
            "copy_edges", (conn, source_id, note_id)
        ),
    )
    monkeypatch.setattr(
        operations.actions,
        "find_tag_by_name",
        lambda _conn, name: {"tag_id": 9} if name == "note" else None,
    )
    monkeypatch.setattr(
        operations.actions,
        "ensure_relation",
        lambda conn, rel_id: calls.setdefault("ensure_relation", (conn, rel_id)),
    )
    monkeypatch.setattr(
        operations.actions,
        "add_file_edge",
        lambda conn, src, dst, rel: calls.setdefault(
            "add_edge", (conn, src, dst, rel)
        ),
    )

    result = operations.create_note_file(
        7,
        root_key="/tmp",
        rel_path="Notes:x.multae",
        original_name="Notes:x.multae",
        copy_tags=True,
        copy_edges=True,
        tag_id=5,
    )

    assert result == 91
    assert recorder.entered == recorder.exited == 1
    assert calls["create"] == (
        recorder.conn,
        {
            "root_key": "/tmp",
            "rel_path": "Notes:x.multae",
            "original_name": "Notes:x.multae",
            "tag_ids": [4, 5],
        },
    )
    assert calls["copy_edges"] == (recorder.conn, 7, 91)
    assert calls["ensure_relation"] == (recorder.conn, 9)
    assert calls["add_edge"] == (recorder.conn, 91, 7, 9)


def test_create_note_file_skips_copy_when_disabled(monkeypatch):
    recorder = Recorder()
    copied = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.service,
        "file_page",
        lambda _conn, file_id: {"file_id": file_id, "tags": [{"tag_id": 4}]},
    )
    monkeypatch.setattr(
        operations.actions,
        "create_file_record",
        lambda conn, **kwargs: 92,
    )
    monkeypatch.setattr(
        operations.actions,
        "copy_file_relations",
        lambda *args: copied.append(args),
    )
    monkeypatch.setattr(
        operations.actions,
        "find_tag_by_name",
        lambda *_: {"tag_id": 9},
    )
    monkeypatch.setattr(operations.actions, "ensure_relation", lambda *_: None)
    monkeypatch.setattr(operations.actions, "add_file_edge", lambda *_: None)

    operations.create_note_file(
        7,
        root_key="/tmp",
        rel_path="Notes:x.multae",
        original_name="Notes:x.multae",
        copy_tags=False,
        copy_edges=False,
    )

    assert copied == []


def test_rename_file_on_disk_moves_file_and_updates_path(monkeypatch, tmp_path):
    from contextlib import contextmanager

    old = tmp_path / "old.txt"
    old.write_text("body", encoding="utf-8")
    calls: dict[str, object] = {}

    @contextmanager
    def connect():
        yield object()

    monkeypatch.setattr(operations.db, "connect", connect)
    monkeypatch.setattr(
        operations.service,
        "file_page",
        lambda _conn, _file_id: {"file": {"root_key": str(tmp_path), "rel_path": "old.txt"}},
    )
    recorder = Recorder()
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(
        operations.actions,
        "rename_file_record",
        lambda _conn, file_id, name: calls.update(file_id=file_id, name=name),
    )
    monkeypatch.setattr(
        operations.actions,
        "update_file_path",
        lambda _conn, file_id, *, root_key, rel_path: calls.update(
            path_id=file_id, root_key=root_key, rel_path=str(rel_path)
        ),
    )

    result = operations.rename_file_on_disk(7, "new.txt")

    assert result == tmp_path / "new.txt"
    assert not old.exists()
    assert result.read_text(encoding="utf-8") == "body"
    assert calls == {
        "file_id": 7,
        "name": "new.txt",
        "path_id": 7,
        "root_key": tmp_path.resolve(),
        "rel_path": "new.txt",
    }
    assert recorder.entered == recorder.exited == 1


def test_rename_file_on_disk_rejects_existing_target(monkeypatch, tmp_path):
    from contextlib import contextmanager

    (tmp_path / "old.txt").write_text("old", encoding="utf-8")
    (tmp_path / "new.txt").write_text("new", encoding="utf-8")

    @contextmanager
    def connect():
        yield object()

    monkeypatch.setattr(operations.db, "connect", connect)
    monkeypatch.setattr(
        operations.service,
        "file_page",
        lambda _conn, _file_id: {"file": {"root_key": str(tmp_path), "rel_path": "old.txt"}},
    )

    with pytest.raises(actions.ActionError, match="已存在同名文件"):
        operations.rename_file_on_disk(7, "new.txt")
    assert (tmp_path / "old.txt").exists()
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == "new"


def test_rename_file_on_disk_rolls_back_when_transaction_fails(monkeypatch, tmp_path):
    from contextlib import contextmanager

    old = tmp_path / "old.txt"
    old.write_text("body", encoding="utf-8")

    @contextmanager
    def connect():
        yield object()

    @contextmanager
    def failing_transaction():
        raise RuntimeError("db down")
        yield

    monkeypatch.setattr(operations.db, "connect", connect)
    monkeypatch.setattr(
        operations.service,
        "file_page",
        lambda _conn, _file_id: {"file": {"root_key": str(tmp_path), "rel_path": "old.txt"}},
    )
    monkeypatch.setattr(operations.writes, "transaction", failing_transaction)

    with pytest.raises(RuntimeError, match="db down"):
        operations.rename_file_on_disk(7, "new.txt")
    assert old.exists()
    assert not (tmp_path / "new.txt").exists()


def test_create_owner_session_returns_none_before_setup(monkeypatch):
    recorder = Recorder()
    created: list[tuple[object, int]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.accounts, "get_owner", lambda _conn: None)
    monkeypatch.setattr(
        operations.accounts,
        "create_session",
        lambda conn, account_id: created.append((conn, account_id)) or "unused",
    )

    assert operations.create_owner_session() is None
    assert created == []
    assert recorder.entered == recorder.exited == 1


def test_create_owner_session_logs_in_the_existing_owner(monkeypatch):
    recorder = Recorder()
    owner = {
        "account_id": 4,
        "username": "owner",
        "display_name": "Owner",
        "is_owner": True,
    }
    viewer = object()
    created: list[tuple[object, int]] = []
    viewers: list[tuple[object, dict[str, object]]] = []
    monkeypatch.setattr(operations.writes, "transaction", recorder.transaction)
    monkeypatch.setattr(operations.accounts, "get_owner", lambda _conn: owner)
    monkeypatch.setattr(
        operations.accounts,
        "create_session",
        lambda conn, account_id: created.append((conn, account_id)) or "owner-token",
    )
    monkeypatch.setattr(
        operations.accounts,
        "viewer_for_account",
        lambda conn, row: viewers.append((conn, row)) or viewer,
    )

    result = operations.create_owner_session()

    assert result == ("owner-token", viewer)
    assert created == [(recorder.conn, 4)]
    assert viewers == [(recorder.conn, owner)]
    assert recorder.entered == recorder.exited == 1
