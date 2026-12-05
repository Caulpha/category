"""Command-mode behavior that does not need a live GTK widget."""

from __future__ import annotations

from category_app.vim import NORMAL, VimEngine


def _engine(command: str) -> VimEngine:
    engine = VimEngine.__new__(VimEngine)
    engine.command_prefix = ":"
    engine.command_text = command
    engine.mode = NORMAL
    engine.command_history = []
    engine.command_index = 0
    engine._line = 0
    engine._message = ""
    engine._goto_line = lambda line: setattr(engine, "_line", line)  # type: ignore[method-assign]
    engine.cursor = lambda: (engine._line, 0)  # type: ignore[method-assign]
    engine._status = lambda message=None: setattr(engine, "_message", message or "")  # type: ignore[method-assign]
    return engine


def test_line_number_command_jumps_to_that_line() -> None:
    engine = _engine("12")
    engine._execute_command()
    assert engine._line == 11
    assert engine._message == "第 12 行"
    assert engine.command_history == [":12"]


def test_line_number_command_treats_zero_as_the_first_line() -> None:
    engine = _engine("0")
    engine._execute_command()
    assert engine._line == 0
    assert engine._message == "第 1 行"
