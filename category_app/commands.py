"""Application commands shared by shortcuts and the command palette.

The registry keeps UI entry points declarative: a command has one stable id,
a user-facing title and a zero-argument callable.  Shortcuts refer to the same
ids, so adding a command does not require another branch in the key handler.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass(frozen=True)
class Command:
    """One runnable application action."""

    ident: str
    title: str
    run: Callable[[], None]
    shortcut_key: str | None = None
    detail: str = ""
    enabled: Callable[[], bool] | None = None

    def is_enabled(self) -> bool:
        return self.enabled is None or bool(self.enabled())


class CommandRegistry:
    """Small ordered registry with duplicate-id protection."""

    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}

    def add(self, command: Command) -> Command:
        if command.ident in self._commands:
            raise ValueError(f"duplicate command id: {command.ident}")
        self._commands[command.ident] = command
        return command

    def get(self, ident: str) -> Command | None:
        return self._commands.get(ident)

    def all(self) -> list[Command]:
        return list(self._commands.values())

    def ids(self) -> tuple[str, ...]:
        return tuple(self._commands)

    def with_shortcuts(self) -> Iterable[Command]:
        return (command for command in self._commands.values() if command.shortcut_key)
