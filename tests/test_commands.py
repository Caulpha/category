from __future__ import annotations

import pytest

from category_app.commands import Command, CommandRegistry


def test_registry_preserves_order_and_rejects_duplicates() -> None:
    registry = CommandRegistry()
    registry.add(Command("one", "One", lambda: None))
    registry.add(Command("two", "Two", lambda: None))
    assert registry.ids() == ("one", "two")
    with pytest.raises(ValueError, match="duplicate command id"):
        registry.add(Command("one", "One again", lambda: None))


def test_shortcut_commands_and_enabled_state() -> None:
    registry = CommandRegistry()
    registry.add(Command("plain", "Plain", lambda: None))
    registry.add(Command("keyed", "Keyed", lambda: None, shortcut_key="<Control>k"))
    assert [item.ident for item in registry.with_shortcuts()] == ["keyed"]

    enabled = False
    command = Command("toggle", "Toggle", lambda: None, enabled=lambda: enabled)
    assert command.is_enabled() is False
    enabled = True
    assert command.is_enabled() is True
