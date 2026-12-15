"""Temporary single-block editing in the main Multae editor."""

from __future__ import annotations

from dataclasses import dataclass

from .multae_blocks import Block, block_source


@dataclass
class TreeBlockEdit:
    """State for editing one block in the main Multae editor."""

    path: tuple[int, ...]
    title: str
    level: int
    source: str
    before: str
    editor_expanded: bool
    preview_expanded: bool
    cursor_offset: int = 0
    dirty: bool = False


class MultaeTreeEditMixin:
    """Switch the main editor between whole-document and single-block text."""

    def _update_tree_edit_dirty(self) -> None:
        edit = self._tree_edit
        if edit is None:
            return
        edit.dirty = self._buffer_text() != edit.source
        if self.on_title_changed is not None:
            self.on_title_changed(self.tab_title())

    def _replace_source_text(
        self, text: str, *, cursor_offset: int | None = None
    ) -> None:
        if self._source_buffer is None:
            return
        self._reset_recent()
        buffer = self._source_buffer
        was_loading = self._loading
        self._loading = True
        try:
            buffer.set_text(text)
            if cursor_offset is not None:
                offset = max(0, min(int(cursor_offset), buffer.get_char_count()))
                iterator = buffer.get_iter_at_offset(offset)
                buffer.place_cursor(iterator)
                if self._text_view is not None:
                    self._text_view.scroll_to_iter(iterator, 0.1, False, 0.0, 0.0)
        finally:
            self._loading = was_loading

    def _sync_tree_editor_chrome(self, editing: bool) -> None:
        head = getattr(self, "_editor_head", None)
        if head is not None:
            head.set_visible(not editing)
        info = getattr(self, "_editor_info", None)
        if info is not None:
            info.set_visible(not editing)

    def _begin_tree_block_edit(self, block: Block | None = None) -> bool:
        if self._view_mode != "tree" or self._tree_edit is not None:
            return False
        if self._tree_view is None or self._source_buffer is None:
            return False
        if block is None:
            block = self._tree_view.selected_block()
        if block is None:
            self._set_status("请先选择要编辑的块")
            return False
        source = block_source(block)
        cursor = int(self._source_buffer.get_property("cursor-position"))
        self._tree_edit = TreeBlockEdit(
            path=tuple(block.path),
            title=block.title,
            level=block.level,
            source=source,
            before=self._buffer_text(),
            editor_expanded=self._editor_expanded,
            preview_expanded=self._preview_expanded,
            cursor_offset=cursor,
        )
        self._sync_tree_editor_chrome(True)
        self._view_stack.set_visible_child_name("document")
        if self._outline_panel is not None:
            self._outline_panel.set_visible(False)
        self._editor_expanded = True
        self._preview_expanded = False
        self._apply_pane_state(focus_editor=True)
        title_end = source.find("\n")
        self._replace_source_text(
            source, cursor_offset=title_end + 1 if title_end >= 0 else len(source)
        )
        self._set_status(f"正在编辑块「{block.title}」；完成块编辑后返回块视图")
        return True

    def _finish_tree_block_edit(self) -> bool:
        edit = self._tree_edit
        if edit is None:
            return True
        if self._tree_view is None or self._source_buffer is None:
            return False
        text = self._buffer_text()
        changed = text != edit.source
        if changed:
            errors = self._tree_view.apply_block_source(edit.path, text)
            if errors:
                self._set_status("块内容有误：" + "；".join(errors))
                return False
        else:
            self._replace_source_text(edit.before, cursor_offset=edit.cursor_offset)
        if self._source_buffer is not None:
            offset = max(0, min(edit.cursor_offset, self._source_buffer.get_char_count()))
            self._source_buffer.place_cursor(self._source_buffer.get_iter_at_offset(offset))
        self._tree_edit = None
        self._sync_tree_editor_chrome(False)
        self._view_stack.set_visible_child_name("tree")
        if self._outline_panel is not None:
            self._outline_panel.set_visible(False)
        self._editor_expanded = edit.editor_expanded
        self._preview_expanded = edit.preview_expanded
        self._apply_pane_state()
        self._refresh_after_body_change()
        if changed:
            self._set_status("块修改已应用到正文；按保存写入文件")
        else:
            self._set_status("已返回块视图")
        return True
