"""Pure tests for the window workspace state."""

from __future__ import annotations

from pathlib import Path

from category_app.workspace import MAX_TABS, WorkspaceState


def _tab(name: str) -> dict[str, object]:
    return {"title": name, "name": name, "history": [], "hindex": -1}


def test_add_and_select_tabs() -> None:
    state = WorkspaceState(current_dir=Path("/tmp"))
    state.add_tab(_tab("one"))
    state.add_tab(_tab("two"))
    assert state.tab_count() == 2
    assert state.current() is not None
    assert state.current()["name"] == "two"  # type: ignore[index]
    assert state.select_tab(0)
    assert state.current_tab == 0
    assert not state.select_tab(9)


def test_remove_tab_keeps_a_valid_current_index() -> None:
    state = WorkspaceState(current_dir=Path("/tmp"))
    state.add_tab(_tab("one"))
    state.add_tab(_tab("two"))
    state.add_tab(_tab("three"))
    assert state.remove_tab(1) is not None
    assert state.current_tab == 1
    assert state.current()["name"] == "three"  # type: ignore[index]
    assert state.remove_tab(0) is not None
    assert state.remove_tab(0) is not None
    assert state.current_tab == -1
    assert state.current() is None


def test_max_tab_limit() -> None:
    state = WorkspaceState(current_dir=Path("/tmp"))
    for index in range(MAX_TABS):
        assert state.can_open_tab()
        state.add_tab(_tab(str(index)))
    assert not state.can_open_tab()


def test_history_push_truncates_forward_entries() -> None:
    state = WorkspaceState(current_dir=Path("/tmp"))
    tab = _tab("one")
    state.add_tab(tab)
    for value in ("a", "b", "c"):
        state.push_history(tab, {"id": value})
    assert tab["hindex"] == 2
    assert state.step_history(tab, -1) == {"id": "b"}
    state.push_history(tab, {"id": "d"})
    assert tab["history"] == [{"id": "a"}, {"id": "b"}, {"id": "d"}]
    assert tab["hindex"] == 2


def test_step_history_rejects_out_of_range() -> None:
    state = WorkspaceState(current_dir=Path("/tmp"))
    tab = _tab("one")
    state.add_tab(tab)
    assert state.step_history(tab, -1) is None
    state.push_history(tab, {"id": "a"})
    assert state.step_history(tab, 1) is None


def test_window_modules_use_workspace_state() -> None:
    """Window mixins must not keep their own workspace state."""

    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "category_app"
    forbidden = {"tabs", "current_tab", "rows", "current_dir", "expanded", "section_open"}
    for name in (
        "app.py", "tabs.py", "shell.py", "settings_page.py", "sidebar.py",
        "virtual_dirs.py", "file_actions.py", "search_page.py", "directory_actions.py",
    ):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            if not (isinstance(node.value, ast.Name) and node.value.id == "self"):
                continue
            if node.attr in forbidden:
                raise AssertionError(f"{name}: use self.workspace instead of self.{node.attr}")
