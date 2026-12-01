from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from category_app import virtual_dirs


def test_with_default_format_adds_suffix_only_when_missing() -> None:
    assert virtual_dirs._with_default_format("note", "multae") == "note.multae"
    assert virtual_dirs._with_default_format("notes.md", "multae") == "notes.md"
    assert virtual_dirs._with_default_format("  notes  ", ".md") == "notes.md"
    assert virtual_dirs._with_default_format("", "multae") == ""
    assert virtual_dirs._with_default_format("note", "") == "note.md"


class _Dummy(virtual_dirs.VirtualDirsMixin):
    def __init__(self, fmt: str) -> None:
        self.config = SimpleNamespace(new_file_format=fmt)
        self.error = ""
        self.refreshed = False

    def _error(self, message: str) -> None:
        self.error = message

    def refresh(self) -> None:
        self.refreshed = True

    def _schedule_semantic_refresh(self) -> None:
        pass


def test_virtual_add_creates_multae_container(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []

    def fake_register(**kwargs):
        calls.append(kwargs)
        return 1

    monkeypatch.setattr(virtual_dirs.service, "DEFAULT_DIR", tmp_path)
    monkeypatch.setattr(virtual_dirs.service, "ensure_managed_dirs", lambda: None)
    monkeypatch.setattr(virtual_dirs.operations, "register_file", fake_register)

    dummy = _Dummy("multae")
    dummy._do_add_virtual_file(1, 2, "note")

    target = tmp_path / "note.multae"
    assert target.exists()
    assert target.read_bytes().startswith(b"MULTAE")
    assert calls
    assert calls[0]["rel_path"] == Path("default") / "note.multae"
    assert calls[0]["original_name"] == "note.multae"
    assert calls[0]["tag_ids"] == [2]
    assert dummy.refreshed


def test_virtual_add_keeps_explicit_suffix(tmp_path: Path, monkeypatch) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(virtual_dirs.service, "DEFAULT_DIR", tmp_path)
    monkeypatch.setattr(virtual_dirs.service, "ensure_managed_dirs", lambda: None)
    monkeypatch.setattr(
        virtual_dirs.operations,
        "register_file",
        lambda **kwargs: calls.append(kwargs) or 1,
    )

    dummy = _Dummy("multae")
    dummy._do_add_virtual_file(1, 2, "notes.md")

    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == ""
    assert calls[0]["original_name"] == "notes.md"


class _Rows(list):
    pass


class _RenderDummy(virtual_dirs.VirtualDirsMixin):
    def __init__(self) -> None:
        self.list = _Rows()
        self.workspace = SimpleNamespace(
            expanded={"v1", "v1/2"},
            rows=[],
        )

    def _row(self, entry, _depth=0, **_kwargs):
        return dict(entry)

    def _append_row(self, row):
        self.list.append(row)
        self.workspace.rows.append(row)

    def _section_row(self, *_args, **_kwargs):
        pass


def test_render_virtual_reuses_one_connection_for_children(monkeypatch):
    connects = 0
    seen_connections: list[object] = []

    @contextmanager
    def fake_connect():
        nonlocal connects
        connects += 1
        conn = object()
        yield conn

    def fake_root(conn, tag_id):
        seen_connections.append(conn)
        assert tag_id == 1
        return {
            "tag": {"tag_id": 1, "tag_name": "root"},
            "files": [],
            "children": [{"tag_id": 2}],
        }

    def fake_node(conn, root_id, tag_id):
        seen_connections.append(conn)
        assert (root_id, tag_id) == (1, 2)
        return {
            "tag": {"tag_id": 2, "tag_name": "child"},
            "files": [],
            "children": [],
        }

    monkeypatch.setattr(virtual_dirs.db, "connect", fake_connect)
    monkeypatch.setattr(virtual_dirs.service, "virtual_root", fake_root)
    monkeypatch.setattr(virtual_dirs.service, "virtual_node", fake_node)

    dummy = _RenderDummy()
    dummy._render_virtual(1, 0, "v1", 1, None)

    assert connects == 1
    assert seen_connections[0] is seen_connections[1]
    assert [row["name"] for row in dummy.workspace.rows] == ["root", "child"]
