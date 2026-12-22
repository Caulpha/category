from __future__ import annotations

import re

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


def test_toggle_shortcuts_reach_plugin_page_controls() -> None:
    calls: list[str] = []

    class Page:
        def toggle_editor(self) -> bool:
            calls.append("editor")
            return True

        def toggle_preview(self) -> bool:
            calls.append("preview")
            return True

    class Workspace:
        def current(self) -> dict[str, object]:
            return {"page": Page()}

    class Status:
        def set_text(self, _text: str) -> None:
            pass

    window = _Window()
    window.workspace = Workspace()
    window.status = Status()
    window._toggle_current_editor()
    window._toggle_current_preview()

    assert calls == ["editor", "preview"]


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


class _TimeApp:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def _shortcut_matches(self, action: str, keyval: int, _state: int) -> bool:
        self.calls.append(action)
        return action == "insert_time" and keyval == Gdk.KEY_t


class _TimeBuffer:
    def __init__(self) -> None:
        self.inserted: list[str] = []
        self.events: list[str] = []

    def begin_user_action(self) -> None:
        self.events.append("begin")

    def insert_at_cursor(self, text: str) -> None:
        self.inserted.append(text)

    def end_user_action(self) -> None:
        self.events.append("end")


class _TimeView:
    def __init__(self, *, editable: bool = True) -> None:
        self.editable = editable
        self.sensitive = True

    def get_editable(self) -> bool:
        return self.editable

    def is_sensitive(self) -> bool:
        return self.sensitive


class _PassAssist:
    def handle_key(self, _keyval: int, _state: int) -> bool:
        return False


def test_insert_time_shortcut_matches_configured_accelerator() -> None:
    window = _Window()
    window.config = type(
        "Config",
        (),
        {"data": {"shortcuts": {"insert_time": "<Control>t"}}},
    )()
    assert window._shortcut_matches(
        "insert_time", Gdk.KEY_t, Gdk.ModifierType.CONTROL_MASK
    )
    assert not window._shortcut_matches("insert_time", Gdk.KEY_t, 0)


def test_carpe_insert_time_shortcut_inserts_at_cursor() -> None:
    from category_app.editor import CarpeEditor

    editor = CarpeEditor.__new__(CarpeEditor)
    editor.app = _TimeApp()
    editor.vim = None
    editor._assist = _PassAssist()
    editor.view = _TimeView()
    editor.buffer = _TimeBuffer()

    assert editor._on_key(None, Gdk.KEY_t, 0, Gdk.ModifierType.CONTROL_MASK) is True
    assert editor.app.calls == ["insert_time"]
    assert len(editor.buffer.inserted) == 1
    assert re.fullmatch(r"\(\d{2}:\d{2}\)", editor.buffer.inserted[0])
    assert editor.buffer.events == ["begin", "end"]


def test_multae_insert_time_shortcut_inserts_at_cursor() -> None:
    from category_app.multae_view import MultaeView

    view = MultaeView.__new__(MultaeView)
    view.app = _TimeApp()
    view._busy = False
    view.read_only = False
    view._vim = None
    view._assist = _PassAssist()
    view._text_view = _TimeView()
    view._source_buffer = _TimeBuffer()

    assert view._on_key(None, Gdk.KEY_t, 0, Gdk.ModifierType.CONTROL_MASK) is True
    assert view.app.calls == ["insert_time"]
    assert len(view._source_buffer.inserted) == 1
    assert re.fullmatch(r"\(\d{2}:\d{2}\)", view._source_buffer.inserted[0])


def test_insert_time_shortcut_respects_read_only_and_editability() -> None:
    from category_app.editor import CarpeEditor
    from category_app.multae_view import MultaeView

    editor = CarpeEditor.__new__(CarpeEditor)
    editor.app = _TimeApp()
    editor.vim = None
    editor._assist = _PassAssist()
    editor.view = _TimeView(editable=False)
    editor.buffer = _TimeBuffer()
    assert editor._on_key(None, Gdk.KEY_t, 0, Gdk.ModifierType.CONTROL_MASK) is False
    assert editor.buffer.inserted == []

    view = MultaeView.__new__(MultaeView)
    view.app = _TimeApp()
    view._busy = False
    view.read_only = True
    view._vim = None
    view._assist = _PassAssist()
    view._text_view = _TimeView()
    view._source_buffer = _TimeBuffer()
    assert view._on_key(None, Gdk.KEY_t, 0, Gdk.ModifierType.CONTROL_MASK) is False
    assert view._source_buffer.inserted == []
