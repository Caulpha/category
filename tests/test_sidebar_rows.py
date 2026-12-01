"""Row reuse and reconciliation behavior for the sidebar tree."""

from __future__ import annotations

import pytest

from category_app.sidebar_rows import SidebarRowReconciler, entry_row_key


class FakeList:
    def __init__(self, rows: list[object]):
        self.rows = list(rows)
        self.operations: list[str] = []
        for row in self.rows:
            row.parent = self

    def get_first_child(self):
        return self.rows[0] if self.rows else None

    def get_ancestor(self, _kind):
        return None

    def remove(self, row):
        self.operations.append("remove")
        self.rows.remove(row)
        row.parent = None

    def insert(self, row, index):
        self.operations.append("insert")
        self.rows.insert(index, row)
        row.parent = self

    def get_row_at_index(self, index):
        return self.rows[index] if 0 <= index < len(self.rows) else None


class Node:
    def __init__(self, name: str):
        self.name = name
        self.next: "Node | None" = None
        self.parent = None

    def get_next_sibling(self):
        return self.next

    def get_parent(self):
        return self.parent


def link(nodes: list[Node]) -> None:
    for left, right in zip(nodes, nodes[1:]):
        left.next = right


def render(listbox: FakeList, rows: list[Node]) -> SidebarRowReconciler:
    reconciler = SidebarRowReconciler(listbox)
    reconciler.begin()
    for row in rows:
        reconciler.append(row)
    return reconciler


def test_entry_key_distinguishes_kinds_and_uses_stable_identity():
    assert entry_row_key({"kind": "vdir", "path_key": "v1:2"}) == "vdir:v1:2"
    assert entry_row_key({"name": "note.md", "path": "/tmp/note.md"}) == "file:/tmp/note.md"
    assert entry_row_key({"is_dir": True, "path": "/tmp/dir"}) == "dir:/tmp/dir"


def test_reconcile_removes_and_reorders_without_duplicates():
    first, second, third, fourth = (Node(name) for name in "abcd")
    link([first, second, third])
    listbox = FakeList([first, second, third])
    reconciler = render(listbox, [first, third, fourth])

    reconciler.reconcile()

    assert listbox.rows == [first, third, fourth]
    assert listbox.operations


def test_reconcile_skips_identical_sequence_without_touching_gtk():
    only = Node("only")
    listbox = FakeList([only])
    reconciler = render(listbox, [only])

    reconciler.reconcile()

    assert listbox.rows == [only]
    assert listbox.operations == []


def test_take_matches_key_and_fingerprint_and_consumes_candidate():
    entry = {"name": "note.md", "path": "/tmp/note.md", "is_dir": False}
    old = Node("old")
    old.entry = {"name": "old"}
    old._sidebar_key = entry_row_key(entry)
    old._sidebar_fp = (0, False, dict(entry))
    listbox = FakeList([old])
    reconciler = render(listbox, [])

    assert reconciler.take(entry_row_key(entry), (0, False, dict(entry))) is old
    assert reconciler.take(entry_row_key(entry), (0, False, dict(entry))) is None


def test_take_keeps_candidate_when_fingerprint_differs():
    entry = {"name": "note.md", "path": "/tmp/note.md", "is_dir": False}
    old = Node("old")
    old._sidebar_key = entry_row_key(entry)
    old._sidebar_fp = (1, True, dict(entry))
    listbox = FakeList([old])
    reconciler = render(listbox, [])

    assert reconciler.take(entry_row_key(entry), (0, False, dict(entry))) is None
    assert reconciler.take(entry_row_key(entry), (1, True, dict(entry))) is old


def test_render_transaction_rejects_use_outside_begin():
    reconciler = SidebarRowReconciler(FakeList([]))

    with pytest.raises(RuntimeError):
        reconciler.take("file:/tmp/a", None)
    with pytest.raises(RuntimeError):
        reconciler.append(Node("a"))
    with pytest.raises(RuntimeError):
        reconciler.reconcile()
