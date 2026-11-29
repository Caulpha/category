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
