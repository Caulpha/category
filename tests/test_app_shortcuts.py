from __future__ import annotations

import gi

gi.require_version("Gdk", "4.0")

from gi.repository import Gdk  # noqa: E402

from category_app.app_commands import CommandsMixin  # noqa: E402


class _Window(CommandsMixin):
    """Only the shortcut methods are exercised in this test."""

    def __init__(self) -> None:
        self.executed: list[str] = []
        self.config = type("Config", (), {"data": {"shortcuts": {}}})()
        self._commands = type(
            "Commands",
            (),
            {"with_shortcuts": lambda self: []},
        )()

    def _execute_command(self, ident: str) -> None:
        self.executed.append(ident)


def test_bare_control_is_left_for_the_input_method() -> None:
    window = _Window()

    assert window._on_app_shortcut(None, Gdk.KEY_Control_L, 0, 0) is False
    assert window._on_app_shortcut(None, Gdk.KEY_Control_R, 0, 0) is False


def test_control_shortcuts_are_still_consumed() -> None:
    window = _Window()
    window.config = type(
        "Config",
        (),
        {"data": {"shortcuts": {"toggle_editor": "<Control>e"}}},
    )()
    command = type(
        "Command",
        (),
        {"ident": "toggle_editor", "shortcut_key": "toggle_editor"},
    )()
    window._commands = type(
        "Commands",
        (),
        {"with_shortcuts": lambda self: [command]},
    )()

    assert window._on_app_shortcut(
        None, Gdk.KEY_e, 0, Gdk.ModifierType.CONTROL_MASK
    ) is True
    assert window.executed == ["toggle_editor"]


def test_save_shortcut_runs_after_the_input_method() -> None:
    window = _Window()
    saved: list[bool] = []
    window._save_current = lambda: saved.append(True)  # type: ignore[method-assign]

    assert window._on_save_shortcut(
        None, Gdk.KEY_s, 0, Gdk.ModifierType.CONTROL_MASK
    ) is True
    assert saved == [True]
    assert window._on_save_shortcut(None, Gdk.KEY_s, 0, 0) is False
    assert saved == [True]


def test_editors_leave_ctrl_s_for_the_window_bubble_handler() -> None:
    from category_app.editor import CarpeEditor
    from category_app.multae_view import MultaeView

    saved: list[str] = []
    editor = CarpeEditor.__new__(CarpeEditor)
    editor.vim = None
    editor.save = lambda: saved.append("carpe")  # type: ignore[method-assign]
    assert editor._on_key(None, Gdk.KEY_s, 0, Gdk.ModifierType.CONTROL_MASK) is False
    assert saved == []

    view = MultaeView.__new__(MultaeView)
    view._busy = False
    view._vim = None
    view._save_text = lambda: saved.append("multae")  # type: ignore[method-assign]
    assert view._on_key(None, Gdk.KEY_s, 0, Gdk.ModifierType.CONTROL_MASK) is False
    assert saved == []
