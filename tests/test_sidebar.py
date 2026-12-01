"""Directory sidebar uses the registered root when listing nested folders."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from category_app import sidebar


class _Rows:
    def append(self, _row):
        pass


class _Workspace:
    def __init__(self, expanded: set[str]):
        self.expanded = expanded
        self.rows: list[object] = []


class _Sidebar(sidebar.SidebarMixin):
    def __init__(self, root: Path):
        self.config = SimpleNamespace(data={"real_roots": [str(root)]})
        self.list = _Rows()
        self.workspace = _Workspace({str(root.resolve()), str((root / "English").resolve())})

    def _row(self, entry, _depth=0, **_kwargs):
        return entry


def test_render_dir_uses_the_configured_root_for_nested_listings(tmp_path, monkeypatch):
    root = (tmp_path / "Learning").resolve()
    nested = root / "English"
    nested.mkdir(parents=True)
    (nested / "from_paper.md").write_text("paper", encoding="utf-8")
    calls: list[tuple[Path, Path | None]] = []

    @contextmanager
    def fake_connect():
        yield None

    def fake_list_dir(_conn, path, *, roots=None):
        calls.append((Path(path), tuple(Path(item) for item in roots or ())))
        if Path(path) == root:
            return {"entries": [{"name": "English", "path": str(nested), "is_dir": True}]}
        return {"entries": [{
            "name": "from_paper.md",
            "path": str(nested / "from_paper.md"),
            "is_dir": False,
            "registered": True,
            "file_id": 3,
            "mime": "text/markdown",
            "tag_count": 0,
        }]}

    monkeypatch.setattr(sidebar.db, "connect", fake_connect)
    monkeypatch.setattr(sidebar.service, "list_dir", fake_list_dir)

    _Sidebar(root)._render_dir(root, 0)

    assert [item[0] for item in calls] == [root, nested]
    assert all(root in item[1] for item in calls)


class _PoolSidebar(sidebar.SidebarMixin):
    def __init__(self, rows: list[object]):
        self._reuse_pool = {"file:/tmp/note.md": rows}
        self._new_rows: list[object] = []

    def _build_row(self, *_args, **_kwargs):
        raise AssertionError("reused row should not be rebuilt")


def test_row_reuses_matching_key_and_fingerprint():
    entry = {"name": "note.md", "path": "/tmp/note.md", "is_dir": False}
    old = SimpleNamespace(
        entry={"name": "old"},
        _sidebar_fp=(0, False, dict(entry)),
    )
    owner = _PoolSidebar([old])

    row = owner._row(entry, 0, False)

    assert row is old
    assert old.entry is entry
    assert owner._reuse_pool["file:/tmp/note.md"] == []


def test_row_does_not_reuse_a_different_fingerprint():
    entry = {"name": "note.md", "path": "/tmp/note.md", "is_dir": False}
    old = SimpleNamespace(_sidebar_fp=(1, True, dict(entry)))
    owner = _PoolSidebar([old])

    assert owner._take_row("file:/tmp/note.md", (0, False, dict(entry))) is None
    assert owner._reuse_pool["file:/tmp/note.md"] == [old]


class _FakeList:
    def __init__(self, rows: list[object]):
        self.rows = list(rows)
        for row in self.rows:
            row.parent = self

    def get_first_child(self):
        return self.rows[0] if self.rows else None

    def get_ancestor(self, _kind):
        return None

    def remove(self, row):
        self.rows.remove(row)
        row.parent = None

    def insert(self, row, index):
        self.rows.insert(index, row)
        row.parent = self

    def get_row_at_index(self, index):
        return self.rows[index] if 0 <= index < len(self.rows) else None


class _Node:
    def __init__(self, name: str):
        self.name = name
        self.next: "_Node | None" = None

    def get_next_sibling(self):
        return self.next

    def get_parent(self):
        return getattr(self, "parent", None)


def _link(nodes: list[_Node]) -> None:
    for left, right in zip(nodes, nodes[1:]):
        left.next = right


def test_reconcile_rows_removes_and_reorders_without_duplicates():
    first, second, third, fourth = (_Node(name) for name in "abcd")
    _link([first, second, third])
    owner = _PoolSidebar([])
    owner.list = _FakeList([first, second, third])
    owner._new_rows = [first, third, fourth]

    owner._reconcile_rows()

    assert owner.list.rows == [first, third, fourth]


def test_reconcile_rows_skips_identical_sequence():
    only = _Node("only")
    owner = _PoolSidebar([])
    owner.list = _FakeList([only])
    owner._new_rows = [only]

    owner._reconcile_rows()

    assert owner.list.rows == [only]
