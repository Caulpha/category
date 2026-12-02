from __future__ import annotations

from category_app.multae_tree_view import MultaeTreeView


class _Block:
    title = "Title"
    body = "Body\n"


class _Editor:
    block = _Block()

    def __init__(self, title: str = "Title", body: str = "Body\n") -> None:
        self.title = title
        self.body = body
        self.errors: list[str] = []

    def values(self) -> tuple[str, str]:
        return self.title, self.body

    def show_errors(self, errors: list[str]) -> None:
        self.errors = list(errors)


def _bare_tree() -> MultaeTreeView:
    return MultaeTreeView.__new__(MultaeTreeView)


def test_save_pending_edit_is_noop_without_an_editor() -> None:
    tree = _bare_tree()
    tree._editing_path = None
    tree._editor = None

    assert tree.save_pending_edit() == []


def test_save_pending_edit_keeps_the_editor_and_syncs_the_block() -> None:
    tree = _bare_tree()
    editor = _Editor("Saved title", "saved body\n")
    tree._editing_path = (0,)
    tree._editor = editor
    calls: list[tuple[object, str, str, bool]] = []

    def apply_block(block, title, body, *, keep_editing=False):
        calls.append((block, title, body, keep_editing))
        return []

    tree._apply_block = apply_block  # type: ignore[method-assign]

    assert tree.save_pending_edit() == []
    assert calls == [(editor.block, "Saved title", "saved body\n", True)]
    assert editor.errors == []
    assert tree._editing_path == (0,)
    assert tree._editor is editor


def test_save_pending_edit_skips_an_unchanged_editor() -> None:
    tree = _bare_tree()
    editor = _Editor("Title", "Body\n")
    tree._editing_path = (0,)
    tree._editor = editor
    calls: list[object] = []

    def apply_block(*args, **kwargs):
        calls.append((args, kwargs))
        return []

    tree._apply_block = apply_block  # type: ignore[method-assign]

    assert tree.save_pending_edit() == []
    assert calls == []


def test_save_pending_edit_shows_validation_errors_and_keeps_editor() -> None:
    tree = _bare_tree()
    editor = _Editor("Bad # title", "body\n")
    tree._editing_path = (0,)
    tree._editor = editor
    tree._apply_block = (  # type: ignore[method-assign]
        lambda block, title, body, *, keep_editing=False: ["标题不能包含标题语法"]
    )

    assert tree.save_pending_edit() == ["标题不能包含标题语法"]
    assert editor.errors == ["标题不能包含标题语法"]
    assert tree._editing_path == (0,)
    assert tree._editor is editor
