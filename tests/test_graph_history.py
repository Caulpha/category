from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from category_app.app_content import ContentActionsMixin
from category_app.tabs import TabsMixin


class _TabWindow(ContentActionsMixin):
    def __init__(self, tab: dict) -> None:
        self.workspace = SimpleNamespace(current=lambda: tab)
        self.refreshed = 0

    def _refresh_tabbar(self) -> None:
        self.refreshed += 1


def _editor_tab(path: Path) -> dict:
    return {
        "editor_path": str(path.resolve()),
        "history": [],
        "hindex": -1,
    }


def test_graph_origin_is_prepended_to_a_fresh_editor_history(tmp_path: Path) -> None:
    path = tmp_path / "note.md"
    tab = _editor_tab(path)
    tab["history"] = [{"kind": "editor", "path": str(path.resolve())}]
    tab["hindex"] = 0
    window = _TabWindow(tab)

    window._seed_quick_open_history(
        {"kind": "root", "id": 7, "source": "graph"}, "carpe", path
    )

    assert tab["history"] == [
        {"kind": "root", "id": 7, "source": "graph"},
        {"kind": "editor", "path": str(path.resolve())},
    ]
    assert tab["hindex"] == 1
    assert window.refreshed == 1


def test_graph_origin_does_not_clobber_a_deeper_history(tmp_path: Path) -> None:
    path = tmp_path / "note.md"
    tab = _editor_tab(path)
    tab["history"] = [
        {"kind": "tag", "id": 1},
        {"kind": "editor", "path": str(path.resolve())},
    ]
    tab["hindex"] = 1
    window = _TabWindow(tab)

    window._seed_quick_open_history(
        {"kind": "root", "id": 7, "source": "graph"}, "carpe", path
    )

    assert tab["history"][0] == {"kind": "tag", "id": 1}
    assert tab["hindex"] == 1
    assert window.refreshed == 0


def test_multae_quick_open_uses_the_same_origin_rule(tmp_path: Path) -> None:
    path = tmp_path / "board.multae"
    tab = {
        "multae_path": str(path.resolve()),
        "history": [{"kind": "multae", "path": str(path.resolve())}],
        "hindex": 0,
    }
    window = _TabWindow(tab)

    window._seed_quick_open_history(
        {"kind": "root", "id": 7, "source": "virtual"}, "multae", path
    )

    assert [spec["kind"] for spec in tab["history"]] == ["root", "multae"]
    assert tab["hindex"] == 1


class _FakeGraph:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.context = None

    def set_root_context(self, tag_id: int, source: str) -> None:
        self.context = (tag_id, source)

    def tab_title(self) -> str:
        return "关系图"


class _RootWindow:
    def __init__(self, page) -> None:
        self.config = SimpleNamespace()
        self._page = page
        self.tab = {"page": page, "history": [], "hindex": 0}
        self.workspace = SimpleNamespace(current=lambda: self.tab)
        self.refreshed = 0

    def _activate_graph_node(self, node) -> None:
        return None

    def _refresh_tabbar(self) -> None:
        self.refreshed += 1


def test_root_graph_history_page_loads_context_and_records_spec(monkeypatch) -> None:
    import category_app.graph_view as graph_view_module

    monkeypatch.setattr(graph_view_module, "GraphView", _FakeGraph)
    window = _RootWindow(None)

    title, built, side = TabsMixin._spec_page(
        window, {"kind": "root", "id": 4, "source": "graph"}
    )

    assert title == "关系图"
    assert isinstance(built, _FakeGraph)
    assert side is None
    window.tab["page"] = built

    TabsMixin._finish_spec_page(
        window, {"kind": "root", "id": 4, "source": "graph"}, built
    )

    assert built.context == (4, "graph")
    assert window.tab["graph_spec"] == {"kind": "root", "id": 4, "source": "graph"}
    assert window.tab["title"] == "关系图"
    assert window.refreshed == 1
