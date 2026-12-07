from __future__ import annotations

import gi

gi.require_version("Gdk", "4.0")

from gi.repository import Gdk  # noqa: E402

from category_app.app_commands import CommandsMixin  # noqa: E402


class _Window(CommandsMixin):
    """Only the shortcut methods are exercised in this test."""


def test_bare_control_press_is_consumed_before_the_editor_sees_it() -> None:
    window = _Window()

    assert window._on_app_shortcut(None, Gdk.KEY_Control_L, 0, 0) is True
    assert window._on_app_shortcut(None, Gdk.KEY_Control_R, 0, 0) is True


def test_bare_control_release_is_consumed_too() -> None:
    window = _Window()

    assert window._on_app_shortcut_release(None, Gdk.KEY_Control_L, 0, 0) is True
    assert window._on_app_shortcut_release(None, Gdk.KEY_Control_R, 0, 0) is True


def test_a_regular_key_is_not_consumed() -> None:
    window = _Window()

    assert window._on_app_shortcut_release(None, Gdk.KEY_a, 0, 0) is False
