"""Pure tests for the .multae document session."""

from __future__ import annotations

from category_app.multae_session import MultaeSession


def test_session_starts_clean() -> None:
    session = MultaeSession()
    assert session.file_id is None
    assert session.body_format == "text/markdown"
    assert session.dirty is False
    assert session.error_text == ""


def test_mark_saved_records_disk_state_and_clears_error() -> None:
    session = MultaeSession(file_id=7, dirty=True, error_text="boom")
    session.mark_saved("body", ("a", 1), 1234)
    assert session.saved_text == "body"
    assert session.saved_pool_sig == ("a", 1)
    assert session.loaded_mtime_ns == 1234
    assert session.dirty is False
    assert session.error_text == ""
    assert session.file_id == 7


def test_refresh_dirty_compares_text_and_pool() -> None:
    session = MultaeSession()
    session.mark_saved("body", ("a", 1), 10)
    assert session.refresh_dirty("body", ("a", 1)) is False
    assert session.refresh_dirty("body ", ("a", 1)) is True
    assert session.refresh_dirty("body", ("a", 2)) is True
    assert session.refresh_dirty("body", ("a", 1)) is False


def test_errors_are_explicit() -> None:
    session = MultaeSession()
    session.set_error("broken")
    assert session.error_text == "broken"
    session.clear_error()
    assert session.error_text == ""


def test_multae_view_does_not_keep_a_second_disk_baseline() -> None:
    """Save/load state must live in MultaeSession, not in the view."""

    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "category_app"
    forbidden = {"_saved_text", "_saved_pool_sig", "_body_format", "_loaded_mtime_ns", "_error_text"}
    for name in ("multae_view.py", "multae_save.py", "multae_history.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute):
                continue
            if not (isinstance(node.value, ast.Name) and node.value.id == "self"):
                continue
            if node.attr in forbidden:
                raise AssertionError(f"{name}: keep this on self.session, not self.{node.attr}")
