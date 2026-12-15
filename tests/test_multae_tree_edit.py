from __future__ import annotations

from pathlib import Path

from category_app.editor import CarpeEditor  # noqa: F401  (keeps GTK imports warm for parity)
from category_app.multae_blocks import block_source, parse_blocks, parse_block_source
from category_app.multae_tree_edit import TreeBlockEdit
from category_app.multae_tree_view import MultaeTreeView
from category_app.multae_view import MultaeView

SAMPLE = """# Alpha

alpha body.

## Beta

beta body.

### Gamma

gamma body.
"""


def _tree(text: str) -> tuple[MultaeTreeView, list[str], list[str]]:
    applied: list[str] = []
    statuses: list[str] = []
    tree = MultaeTreeView.__new__(MultaeTreeView)
    tree._document = parse_blocks(text)
    tree._on_apply = applied.append
    tree.set_text = lambda rendered: None  # type: ignore[method-assign]
    tree._remember_undo = lambda before: None  # type: ignore[method-assign]
    tree._status = statuses.append  # type: ignore[method-assign]
    return tree, applied, statuses


def test_single_block_source_excludes_children() -> None:
    document = parse_blocks(SAMPLE)
    beta = document.find_by_path((0, 0))
    assert beta is not None
    source = block_source(beta)
    assert source == "## Beta\n\nbeta body.\n\n"
    assert "Gamma" not in source


def test_single_block_source_preserves_missing_trailing_newline() -> None:
    document = parse_blocks("# Last\nbody")
    source = block_source(document.blocks[0])
    assert source == "# Last\nbody"


def test_parse_block_source_rejects_multiple_blocks_and_wrong_level() -> None:
    block, errors = parse_block_source("# A\n\nbody\n\n# B\n")
    assert block is None
    assert "只能包含一个 Markdown 标题块" in "；".join(errors)

    block, errors = parse_block_source("### A\n\nbody\n", level=2)
    assert block is None
    assert any("不能修改块标题层级" in error for error in errors)


def test_apply_block_source_updates_only_the_selected_block() -> None:
    tree, applied, statuses = _tree(SAMPLE)
    errors = tree.apply_block_source((0, 0), "## Beta\n\nbeta changed.\n")
    assert errors == []
    assert len(applied) == 1
    rendered = applied[0]
    assert "beta changed." in rendered
    assert "alpha body." in rendered
    assert "### Gamma" in rendered
    assert statuses == ["块已应用到正文，保存后写入文件"]


def test_apply_block_source_rejects_invalid_text_without_applying() -> None:
    tree, applied, _statuses = _tree(SAMPLE)
    errors = tree.apply_block_source((0, 0), "## Beta\n\nediting\n# Another\n")
    assert errors
    assert applied == []
    document = tree._document
    assert document is not None
    beta = document.find_by_path((0, 0))
    assert beta is not None
    assert beta.body == "\nbeta body.\n\n"


def test_apply_block_source_reports_a_missing_path() -> None:
    tree, applied, _statuses = _tree(SAMPLE)
    assert tree.apply_block_source((9,), "## Missing\n\nbody\n") == ["当前块已不存在"]
    assert applied == []


def test_tree_edit_dirty_state_is_included_in_the_view_dirty_state() -> None:
    class _Session:
        dirty = False

    view = MultaeView.__new__(MultaeView)
    view.path = Path("sample.multae")
    view.session = _Session()
    view._tree_edit = None
    assert view.dirty is False
    assert view.tab_title() == "sample.multae"

    view._tree_edit = TreeBlockEdit(
        path=(0,),
        title="Alpha",
        level=1,
        source="# Alpha\n",
        before="# Alpha\n",
        editor_expanded=False,
        preview_expanded=True,
        dirty=True,
    )
    assert view.dirty is True
    assert view.tab_title() == "sample.multae ●"

    view._tree_edit.dirty = False
    assert view.dirty is False
    view.session.dirty = True
    assert view.dirty is True


def test_tree_shortcuts_only_switch_in_the_matching_mode() -> None:
    view = MultaeView.__new__(MultaeView)
    view._view_mode = "tree"
    view._tree_edit = None
    events: list[str] = []

    def begin() -> bool:
        events.append("edit")
        return True

    def finish() -> bool:
        events.append("render")
        return True

    view._begin_tree_block_edit = begin  # type: ignore[method-assign]
    view._finish_tree_block_edit = finish  # type: ignore[method-assign]

    # Render view: only the preview command enters block editing.
    view._toggle_editor_expanded()
    assert events == []
    view._toggle_preview_expanded()
    assert events == ["edit"]

    # Edit view: only the editor command returns to the rendered block view.
    view._tree_edit = TreeBlockEdit(
        path=(0,),
        title="Alpha",
        level=1,
        source="# Alpha\n",
        before="# Alpha\n",
        editor_expanded=True,
        preview_expanded=False,
    )
    view._toggle_preview_expanded()
    assert events == ["edit"]
    view._toggle_editor_expanded()
    assert events == ["edit", "render"]
