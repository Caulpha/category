"""Directory sidebar uses the registered root when listing nested folders."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from category_app import sidebar
from category_app.sidebar_rows import SidebarRowReconciler, entry_row_key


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


class _OldRow:
    def __init__(self, *, entry=None, fingerprint, key="file:/tmp/note.md"):
        self.entry = entry
        self._sidebar_fp = fingerprint
        self._sidebar_key = key

    def get_next_sibling(self):
        return None


class _ListStub:
    def __init__(self, rows: list[object]):
        self.rows = rows

    def get_first_child(self):
        return self.rows[0] if self.rows else None


class _PoolSidebar(sidebar.SidebarMixin):
    def __init__(self, rows: list[object]):
        self.list = _ListStub(rows)
        self.workspace = _Workspace(set())
        self._row_reconciler = SidebarRowReconciler(self.list)
        self._row_reconciler.begin()

    def _build_row(self, *_args, **_kwargs):
        raise AssertionError("reused row should not be rebuilt")


def test_row_reuses_matching_key_and_fingerprint():
    entry = {"name": "note.md", "path": "/tmp/note.md", "is_dir": False}
    old = _OldRow(
        entry={"name": "old"},
        fingerprint=(0, False, dict(entry)),
    )
    owner = _PoolSidebar([old])

    row = owner._row(entry, 0, False)

    assert row is old
    assert old.entry is entry
    assert owner._take_row(entry_row_key(entry), (0, False, dict(entry))) is None


def test_row_does_not_reuse_a_different_fingerprint():
    entry = {"name": "note.md", "path": "/tmp/note.md", "is_dir": False}
    old = _OldRow(fingerprint=(1, True, dict(entry)))
    owner = _PoolSidebar([old])
    key = entry_row_key(entry)

    assert owner._take_row(key, (0, False, dict(entry))) is None
    assert owner._take_row(key, (1, True, dict(entry))) is old


def test_mixin_declares_reconciler_state():
    assert sidebar.SidebarMixin._row_reconciler is None
    assert sidebar.SidebarMixin()._row_reconciler is None


class _RecentSidebar(sidebar.SidebarMixin):
    def __init__(self, records, details):
        self.config = SimpleNamespace(recent_files=lambda: records)
        self._details = details
        self.rows = []

    def _row(self, entry, _depth=0, **_kwargs):
        return entry

    def _append_row(self, row):
        self.rows.append(row)


def test_recent_section_renders_files_and_skips_missing(tmp_path, monkeypatch):
    present = tmp_path / "present.md"
    present.write_text("hello", encoding="utf-8")
    missing = tmp_path / "gone.md"
    records = [
        {"path": str(present), "name": "present.md", "file_id": 7},
        {"path": str(missing), "name": "gone.md"},
    ]
    details = {
        7: {"file_id": 7, "mime": "text/markdown", "original_name": "present.md", "tag_count": 2}
    }

    @contextmanager
    def fake_connect():
        yield None

    monkeypatch.setattr(sidebar.db, "connect", fake_connect)
    monkeypatch.setattr(sidebar.db, "rows", lambda _conn, _sql, _params: list(details.values()))
    owner = _RecentSidebar(records, details)

    owner._render_recent_files()

    assert len(owner.rows) == 1
    entry = owner.rows[0]
    assert entry["name"] == "present.md"
    assert entry["path"] == str(present.resolve())
    assert entry["is_dir"] is False
    assert entry["registered"] is True
    assert entry["file_id"] == 7
    assert entry["tag_count"] == 2
    assert entry["mime"] == "text/markdown"


def test_recent_section_keeps_unregistered_files_clickable(tmp_path, monkeypatch):
    present = tmp_path / "loose.md"
    present.write_text("loose", encoding="utf-8")

    @contextmanager
    def fake_connect():
        yield None

    monkeypatch.setattr(sidebar.db, "connect", fake_connect)
    monkeypatch.setattr(sidebar.db, "rows", lambda *_args: [])
    owner = _RecentSidebar([{"path": str(present), "name": "loose.md"}], {})

    owner._render_recent_files()

    entry = owner.rows[0]
    assert entry["registered"] is False
    assert entry["file_id"] is None
    assert entry["path"] == str(present.resolve())


class _StatusStub:
    def __init__(self):
        self.text = ""

    def set_text(self, value):
        self.text = value


class _RemovableSidebar(sidebar.SidebarMixin):
    def __init__(self, config):
        self.config = config
        self.status = _StatusStub()
        self.refreshed = 0

    def refresh(self, path=None):
        self.refreshed += 1


def test_recent_files_can_be_removed_and_cleared_from_sidebar(tmp_path):
    from category_app.config import Config

    config = Config(tmp_path / "config.json")
    first = tmp_path / "first.md"
    second = tmp_path / "second.md"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    config.remember_recent_file(first, first.name, 1)
    config.remember_recent_file(second, second.name, 2)
    config.data["recent_files"].append(
        {"path": str(tmp_path / "missing.md"), "name": "gone"}
    )
    owner = _RemovableSidebar(config)

    owner._remove_recent_file(str(second))
    assert [item["path"] for item in Config(tmp_path / "config.json").recent_files()] == [
        str(first.resolve()),
        str((tmp_path / "missing.md").resolve()),
    ]
    assert owner.status.text == "已从最近打开移除「second.md」"

    owner._clear_recent_files()
    assert config.recent_files() == []
    assert Config(tmp_path / "config.json").recent_files() == []
    assert owner.status.text == "已清空最近打开"
    assert owner.refreshed == 2


class _GraphSidebar(sidebar.SidebarMixin):
    def __init__(self, roots):
        self.config = SimpleNamespace(data={"graph_roots": roots})
        self.rows = []

    def _section_row(self, text, depth):
        self.rows.append(("section", text, depth))

    def _render_graph_tag(self, tag_id, depth, data=None):
        self.rows.append(("tag", tag_id, depth, data))


def test_graph_section_is_empty_until_a_root_is_added(monkeypatch):
    def fail_connect():
        raise AssertionError("empty graph root list should not query the database")

    monkeypatch.setattr(sidebar.db, "connect", fail_connect)
    owner = _GraphSidebar([])

    owner._render_graph_roots()

    assert owner.rows == []


def test_graph_section_renders_only_configured_roots(monkeypatch):
    from contextlib import contextmanager

    @contextmanager
    def fake_connect():
        yield None

    tags = [
        {"tag_id": 7, "tag_name": "parent"},
        {"tag_id": 9, "tag_name": "other"},
        {"tag_id": 5, "tag_name": "never"},
        {"tag_id": 4, "tag_name": "unlisted"},
    ]
    requested: list[int] = []

    def fake_cached(_conn, ids):
        requested.extend(ids)
        return {tag_id: {"tag_name": f"tag-{tag_id}", "roots": []} for tag_id in ids}

    monkeypatch.setattr(sidebar.db, "connect", fake_connect)
    monkeypatch.setattr(sidebar.service, "graph_directory_tags", lambda _conn: tags)
    monkeypatch.setattr(sidebar.service, "graph_directories_cached", fake_cached)
    owner = _GraphSidebar([9, 7, 3, 5])

    owner._render_graph_roots()

    assert requested == [9, 7, 5]
    assert [(row[0], row[1]) for row in owner.rows] == [
        ("tag", 9),
        ("tag", 7),
        ("tag", 5),
    ]
