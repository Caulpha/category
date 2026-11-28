"""Block tree view for the built-in Multae ``tree`` mode.

The Markdown body remains the source of truth.  The view derives a block tree
from it, shows up to three neighbouring blocks side by side, and edits one
selected block at a time.  Applying an edit writes the reconstructed document
back through the owning ``MultaeView``.
"""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gtk, Pango  # noqa: E402

from .multae_blocks import (
    Block,
    BlockTree,
    escape_heading_lines,
    heading_conflicts,
    parse_blocks,
)

MAX_VISIBLE_BLOCKS = 3


class _BlockList(Gtk.Box):
    """Indented block tree with expandable branches."""

    def __init__(
        self,
        *,
        on_select: Callable[[Block], None],
        root_title: str = "文档",
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._on_select = on_select
        self._collapsed: set[tuple[int, ...]] = set()
        self._current_path: tuple[int, ...] | None = None
        self._blocks: list[Block] = []

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.add_css_class("multae-outline-head")
        title = Gtk.Label(label="块", xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        self._count = Gtk.Label(label="", xalign=0)
        self._count.add_css_class("multae-sub")
        self._count.set_hexpand(True)
        head.append(self._count)
        self.append(head)

        self._root_label = Gtk.Label(label=root_title, xalign=0)
        self._root_label.add_css_class("multae-tree-root")
        self._root_label.set_margin_start(8)
        self._root_label.set_margin_top(2)
        self._root_label.set_margin_bottom(2)
        self._root_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.append(self._root_label)

        self._list = Gtk.ListBox()
        self._list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._list.add_css_class("multae-tree-list")
        self._list.connect("row-activated", self._on_row_activated)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(self._list)
        self.append(scroller)

    def set_document(self, document: BlockTree, root_title: str = "") -> None:
        self._blocks = document.blocks
        if root_title:
            self._root_label.set_text(root_title)
        self._count.set_text(f"{len(self._blocks)} 个块")
        self._render()

    def set_current(self, block: Block | None) -> None:
        self._current_path = block.path if block is not None else None
        self._render()

    def _visible(self, block: Block) -> bool:
        parent = block.parent
        while parent is not None:
            if parent.path in self._collapsed:
                return False
            parent = parent.parent
        return True

    def _render(self) -> None:
        child = self._list.get_first_child()
        while child is not None:
            self._list.remove(child)
            child = self._list.get_first_child()
        for block in self._blocks:
            if not self._visible(block):
                continue
            row = Gtk.ListBoxRow()
            row.add_css_class("multae-tree-row")
            row.set_activatable(True)
            row.set_selectable(False)
            row.set_margin_start(4 + 14 * (block.level - 1))
            row.set_margin_end(4)
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
            if block.children:
                toggle = Gtk.Button(
                    label="▸" if block.path in self._collapsed else "▾"
                )
                toggle.add_css_class("flat")
                toggle.add_css_class("multae-tree-toggle")
                toggle.set_tooltip_text("展开或折叠子块")
                toggle.connect(
                    "clicked",
                    lambda _button, b=block: self._toggle(b),
                )
                box.append(toggle)
            else:
                spacer = Gtk.Box()
                spacer.set_size_request(20, -1)
                box.append(spacer)
            label = Gtk.Label(label=block.title or "（未命名）", xalign=0)
            label.add_css_class("multae-tree-title")
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_hexpand(True)
            box.append(label)
            row.set_child(box)
            if block.path == self._current_path:
                row.add_css_class("multae-tree-current")
            self._list.append(row)
            row._block = block  # type: ignore[attr-defined]

    def _toggle(self, block: Block) -> None:
        if block.path in self._collapsed:
            self._collapsed.remove(block.path)
        else:
            self._collapsed.add(block.path)
        self._render()

    def _on_row_activated(self, _list, row) -> None:
        block = getattr(row, "_block", None)
        if isinstance(block, Block):
            self._on_select(block)


class _BlockEditor(Gtk.Box):
    """Inline editor for exactly one selected block."""

    def __init__(
        self,
        block: Block,
        *,
        on_apply: Callable[[str, str], list[str]],
        on_cancel: Callable[[], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add_css_class("multae-tree-card")
        self.add_css_class("multae-tree-card-editor")
        self.set_size_request(360, -1)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self._on_apply = on_apply
        self._on_cancel = on_cancel
        self._block = block

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        depth = Gtk.Label(label=f"#{block.level}", xalign=0)
        depth.add_css_class("multae-tree-depth")
        head.append(depth)
        self._title = Gtk.Entry()
        self._title.set_text(block.title)
        self._title.set_hexpand(True)
        self._title.set_placeholder_text("块标题")
        head.append(self._title)
        self.append(head)

        self._body = Gtk.TextView()
        self._body.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._body.set_monospace(True)
        self._body.get_buffer().set_text(block.body)
        self._body.set_vexpand(True)
        self._body.set_hexpand(True)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(260)
        scroller.set_child(self._body)
        self.append(scroller)

        self._error = Gtk.Label(xalign=0)
        self._error.add_css_class("multae-tree-error")
        self._error.set_wrap(True)
        self._error.set_visible(False)
        self.append(self._error)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._invalid = Gtk.Label(xalign=0)
        self._invalid.add_css_class("multae-sub")
        self._invalid.set_hexpand(True)
        buttons.append(self._invalid)
        self._escape = Gtk.Button(label="转义标题行")
        self._escape.set_tooltip_text("给会被解析为标题的行加标准反斜杠")
        self._escape.set_visible(False)
        self._escape.connect("clicked", lambda _button: self._escape_conflicts())
        buttons.append(self._escape)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _button: self._on_cancel())
        buttons.append(cancel)
        apply_button = Gtk.Button(label="应用")
        apply_button.add_css_class("suggested-action")
        apply_button.connect("clicked", lambda _button: self._apply())
        buttons.append(apply_button)
        self.append(buttons)

        self._buffer = self._body.get_buffer()
        self._invalid_tag = self._buffer.create_tag("tree-invalid-heading")
        self._invalid_tag.set_property("foreground", "#b3261e")
        self._invalid_tag.set_property("weight", Pango.Weight.BOLD)
        try:
            self._invalid_tag.set_property("underline", Pango.Underline.ERROR)
        except Exception:
            self._invalid_tag.set_property("underline", Pango.Underline.SINGLE)
        self._buffer.connect("changed", self._on_changed)
        self._color_invalid()

    def _body_text(self) -> str:
        return self._buffer.get_text(
            self._buffer.get_start_iter(), self._buffer.get_end_iter(), True
        )

    def _on_changed(self, _buffer) -> None:
        self._error.set_visible(False)
        self._color_invalid()

    def _color_invalid(self) -> None:
        start = self._buffer.get_start_iter()
        end = self._buffer.get_end_iter()
        self._buffer.remove_tag(self._invalid_tag, start, end)
        body = self._body_text()
        conflicts = {line for line, _ in heading_conflicts(body)}
        self._escape.set_visible(bool(conflicts))
        if not conflicts:
            self._invalid.set_text("")
            return
        self._invalid.set_text(f"{len(conflicts)} 行会被解析为标题")
        lines = body.splitlines(keepends=True)
        offset = 0
        for number, line in enumerate(lines, start=1):
            line_end = offset + len(line)
            if number in conflicts:
                a = self._buffer.get_iter_at_offset(offset)
                b = self._buffer.get_iter_at_offset(line_end)
                self._buffer.apply_tag(self._invalid_tag, a, b)
            offset = line_end

    def _escape_conflicts(self) -> None:
        body = self._body_text()
        escaped, count = escape_heading_lines(body)
        if count:
            self._buffer.set_text(escaped)
            self._error.set_text(f"已转义 {count} 行标题")
            self._error.set_visible(True)
        self._color_invalid()

    def _apply(self) -> None:
        errors = self._on_apply(self._title.get_text(), self._body_text())
        if errors:
            self._error.set_text("\n".join(errors))
            self._error.set_visible(True)


class _BlockCard(Gtk.Box):
    """One rendered block card."""

    def __init__(
        self,
        block: Block,
        *,
        current: bool,
        render_html: Callable[[str], str],
        on_edit: Callable[[Block], None] | None = None,
        on_move: Callable[[Block, int], None] | None = None,
        on_delete: Callable[[Block], None] | None = None,
        delete_armed: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("multae-tree-card")
        if current:
            self.add_css_class("multae-tree-card-current")
        self.set_size_request(230, -1)
        self.set_hexpand(True)
        self.set_vexpand(True)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._depth = Gtk.Label(label=f"#{block.level}", xalign=0)
        self._depth.add_css_class("multae-tree-depth")
        head.append(self._depth)
        if current and on_move is not None:
            for label, delta, tip in (
                ("↑", -1, "上移块"),
                ("↓", 1, "下移块"),
            ):
                move = Gtk.Button(label=label)
                move.add_css_class("flat")
                move.add_css_class("multae-tree-edit")
                move.set_tooltip_text(tip)
                move.connect(
                    "clicked", lambda _button, d=delta: on_move(block, d)
                )
                head.append(move)
        if current and on_delete is not None:
            remove = Gtk.Button(label="确认删除" if delete_armed else "删")
            remove.add_css_class("flat")
            remove.add_css_class("multae-tree-edit")
            remove.set_tooltip_text(
                "再点一次确认删除当前块及其子块" if not delete_armed else "确认删除"
            )
            remove.connect("clicked", lambda _button: on_delete(block))
            head.append(remove)
        if current and on_edit is not None:
            edit = Gtk.Button(label="✎")
            edit.add_css_class("flat")
            edit.add_css_class("multae-tree-edit")
            edit.set_tooltip_text("编辑当前块（只允许一块处于编辑状态）")
            edit.connect("clicked", lambda _button: on_edit(block))
            head.append(edit)
        title = Gtk.Label(label=block.title or "（未命名）", xalign=0)
        title.add_css_class("multae-tree-card-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_hexpand(True)
        head.append(title)
        self.append(head)

        path = Gtk.Label(
            label="根" if not block.path else " / ".join(str(i + 1) for i in block.path),
            xalign=0,
        )
        path.add_css_class("multae-tree-card-path")
        self.append(path)

        try:
            html = render_html(block.body if block.body.strip() else "*（空块）*")
        except Exception as exc:  # pragma: no cover - defensive UI path
            html = f"<pre>无法渲染：{exc}</pre>"
        try:
            import gi as _gi

            _gi.require_version("WebKit", "6.0")
            from gi.repository import WebKit

            view = WebKit.WebView()
            view.set_hexpand(True)
            view.set_vexpand(True)
            view.set_size_request(-1, 260)
            view.load_html(html, None)
            self.append(view)
        except Exception:
            body = Gtk.Label(label=block.body or "（空块）", xalign=0)
            body.set_wrap(True)
            body.set_selectable(True)
            body.set_vexpand(True)
            body.set_margin_start(4)
            body.set_margin_end(4)
            self.append(body)


class MultaeTreeView(Gtk.Box):
    """Derived, read-only three-block browser."""

    def __init__(
        self,
        *,
        render_html: Callable[[str], str],
        root_title: str = "文档",
        status: Callable[[str], None] | None = None,
        on_apply: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("multae-tree")
        self._render_html = render_html
        self._root_title = root_title
        self._status_callback = status
        self._on_apply = on_apply
        self._document: BlockTree | None = None
        self._compare_window: Gtk.Window | None = None
        self._compare_view: "MultaeTreeView | None" = None
        self._selected_path: tuple[int, ...] | None = None
        self._editing_path: tuple[int, ...] | None = None
        self._delete_armed_path: tuple[int, ...] | None = None
        self._undo_stack: list[str] = []

        self._list = _BlockList(on_select=self._select, root_title=root_title)
        self._list.set_size_request(190, -1)
        self._list.set_vexpand(True)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._title = Gtk.Label(label="块视图", xalign=0)
        self._title.add_css_class("multae-title")
        self._title.set_hexpand(True)
        self._title.set_margin_start(10)
        self._title.set_margin_top(8)
        title_row.append(self._title)
        self._undo_button = Gtk.Button(label="撤销应用")
        self._undo_button.add_css_class("flat")
        self._undo_button.set_tooltip_text("撤销最近一次在块视图中应用的修改")
        self._undo_button.set_visible(False)
        self._undo_button.connect("clicked", lambda _button: self.undo())
        title_row.append(self._undo_button)
        compare = Gtk.Button(label="新窗口")
        compare.add_css_class("flat")
        compare.set_tooltip_text("在同一文档的独立只读窗口中打开块视图，便于并排对照")
        compare.connect("clicked", lambda _button: self.open_compare_window())
        title_row.append(compare)
        title_row.set_margin_end(10)
        title_row.set_margin_top(8)
        right.append(title_row)
        self._hint = Gtk.Label(
            label="从正文标题派生；选择左侧块查看；最多并排 3 块，点 ✎ 编辑当前块",
            xalign=0,
        )
        self._hint.add_css_class("multae-sub")
        self._hint.set_margin_start(10)
        self._hint.set_margin_bottom(6)
        right.append(self._hint)
        self._cards_scroller = Gtk.ScrolledWindow()
        self._cards_scroller.set_policy(
            Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC
        )
        self._cards_scroller.set_vexpand(True)
        self._cards = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._cards.set_margin_start(10)
        self._cards.set_margin_end(10)
        self._cards.set_margin_bottom(10)
        self._cards_scroller.set_child(self._cards)
        right.append(self._cards_scroller)
        self._empty = Gtk.Label(label="正文还没有 Markdown 标题")
        self._empty.add_css_class("multae-tree-empty")
        right.append(self._empty)

        split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        split.set_wide_handle(True)
        split.set_vexpand(True)
        split.set_start_child(self._list)
        split.set_end_child(right)
        split.set_position(190)
        split.set_resize_start_child(False)
        split.set_shrink_start_child(False)
        self.append(split)

    def open_compare_window(self) -> None:
        """Open a second read-only tree window for side-by-side inspection."""

        if self._compare_window is not None:
            self._compare_window.present()
            return
        window = Gtk.Window()
        window.set_title(f"{self._root_title} · 块对比")
        window.set_default_size(1000, 700)
        view = MultaeTreeView(
            render_html=self._render_html,
            root_title=self._root_title,
            on_apply=None,
        )
        if self._document is not None:
            view.set_text(self._document.render())
        window.set_child(view)
        window.connect("close-request", self._on_compare_closed)
        self._compare_window = window
        self._compare_view = view
        window.present()

    def _on_compare_closed(self, _window) -> bool:
        self._compare_window = None
        self._compare_view = None
        return False

    def set_text(self, text: str) -> None:
        document = parse_blocks(text)
        old_path = self._selected_path
        self._document = document
        self._list.set_document(document, self._root_title)
        selected = None
        if old_path is not None:
            selected = document.find_by_path(old_path)
        if selected is None and document.blocks:
            selected = document.blocks[0]
        self._select(selected)

    def set_root_title(self, title: str) -> None:
        self._root_title = title
        if self._document is not None:
            self._list.set_document(self._document, title)

    def set_font_size(self, _font_size: int | None = None) -> None:
        # Cards use the same rendered page as the normal preview; the page's
        # setter is applied by the owning MultaeView.  Re-render so individually
        # loaded cards also pick up the requested size.
        self._render_cards()

    def selected_block(self) -> Block | None:
        if self._document is None or self._selected_path is None:
            return None
        return self._document.find_by_path(self._selected_path)

    def _select(self, block: Block | None) -> None:
        new_path = block.path if block is not None else None
        if self._delete_armed_path is not None and self._delete_armed_path != new_path:
            self._delete_armed_path = None
        if self._editing_path is not None and self._editing_path != new_path:
            self._editing_path = None
        self._selected_path = new_path
        self._list.set_current(block)
        self._render_cards()
        if block is not None:
            self._title.set_text(f"块 {self._index_of(block) + 1} / {len(self._blocks())}")
            if self._status_callback is not None:
                self._status_callback(f"已选择块：{block.title}")

    def _begin_edit(self, block: Block) -> None:
        if self._on_apply is None:
            return
        self._selected_path = block.path
        self._editing_path = block.path
        self._list.set_current(block)
        self._render_cards()

    def _cancel_edit(self) -> None:
        self._editing_path = None
        self._render_cards()

    def _apply_block(self, block: Block, title: str, body: str) -> list[str]:
        document = self._document
        if document is None:
            return ["文档尚未载入"]
        before = document.render()
        old_title = block.title
        old_body = block.body
        old_dirty = document.dirty
        try:
            document.set_title(block, title)
        except ValueError as exc:
            return [str(exc)]
        document.set_body(block, body)
        errors = document.validate()
        if errors:
            block.title = old_title
            block.body = old_body
            document.dirty = old_dirty
            return errors
        rendered = document.render()
        if self._on_apply is not None:
            try:
                self._on_apply(rendered)
            except Exception as exc:
                return [f"应用失败：{exc}"]
        self._remember_undo(before)
        self._editing_path = None
        self.set_text(rendered)
        if self._status_callback is not None:
            self._status_callback("块已应用到正文，保存后写入文件")
        return []

    def _remember_undo(self, before: str) -> None:
        self._undo_stack.append(before)
        self._undo_stack = self._undo_stack[-20:]
        self._undo_button.set_visible(True)

    def _move_block(self, block: Block, delta: int) -> None:
        document = self._document
        if document is None or self._on_apply is None:
            return
        if not document.can_move(block, delta):
            return
        before = document.render()
        if not document.move(block, delta):
            return
        rendered = document.render()
        try:
            self._on_apply(rendered)
        except Exception as exc:
            if self._status_callback is not None:
                self._status_callback(f"移动失败：{exc}")
            self.set_text(before)
            return
        self._remember_undo(before)
        self._selected_path = block.path
        self._editing_path = None
        self.set_text(rendered)
        if self._status_callback is not None:
            self._status_callback("块已移动；保存后写入文件")

    def _delete_block(self, block: Block) -> None:
        document = self._document
        if document is None or self._on_apply is None:
            return
        if self._delete_armed_path != block.path:
            self._delete_armed_path = block.path
            self._render_cards()
            if self._status_callback is not None:
                self._status_callback("再点一次确认删除当前块及其子块")
            return
        before = document.render()
        index = self._index_of(block)
        if not document.remove(block):
            return
        rendered = document.render()
        try:
            self._on_apply(rendered)
        except Exception as exc:
            if self._status_callback is not None:
                self._status_callback(f"删除失败：{exc}")
            self.set_text(before)
            return
        self._remember_undo(before)
        self._delete_armed_path = None
        self._selected_path = None
        remaining = document.blocks
        selected = remaining[min(index, len(remaining) - 1)] if remaining else None
        if selected is not None:
            self._selected_path = selected.path
        self.set_text(rendered)
        if self._status_callback is not None:
            self._status_callback("块已删除；保存后写入文件")

    def undo(self) -> None:
        if not self._undo_stack or self._on_apply is None:
            return
        text = self._undo_stack.pop()
        try:
            self._on_apply(text)
        except Exception as exc:
            if self._status_callback is not None:
                self._status_callback(f"撤销失败：{exc}")
            self._undo_stack.append(text)
            return
        self._editing_path = None
        self.set_text(text)
        self._undo_button.set_visible(bool(self._undo_stack))
        if self._status_callback is not None:
            self._status_callback("已撤销最近一次块修改")

    def _blocks(self) -> list[Block]:
        return self._document.blocks if self._document is not None else []

    def _index_of(self, block: Block) -> int:
        for index, candidate in enumerate(self._blocks()):
            if candidate is block:
                return index
        return 0

    def _window(self) -> list[Block]:
        blocks = self._blocks()
        if not blocks or self._selected_path is None:
            return []
        selected = self.selected_block()
        if selected is None:
            return []
        index = self._index_of(selected)
        if len(blocks) <= MAX_VISIBLE_BLOCKS:
            return blocks
        start = min(max(0, index - 1), len(blocks) - MAX_VISIBLE_BLOCKS)
        return blocks[start : start + MAX_VISIBLE_BLOCKS]

    def _render_cards(self) -> None:
        child = self._cards.get_first_child()
        while child is not None:
            self._cards.remove(child)
            child = self._cards.get_first_child()
        blocks = self._window()
        self._empty.set_visible(not blocks)
        self._cards_scroller.set_visible(bool(blocks))
        for block in blocks:
            current = block.path == self._selected_path
            if current and block.path == self._editing_path:
                card = _BlockEditor(
                    block,
                    on_apply=lambda title, body, b=block: self._apply_block(b, title, body),
                    on_cancel=self._cancel_edit,
                )
            else:
                editable = self._on_apply is not None
                card = _BlockCard(
                    block,
                    current=current,
                    render_html=self._render_html,
                    on_edit=self._begin_edit if current and editable else None,
                    on_move=self._move_block if current and editable else None,
                    on_delete=self._delete_block if current and editable else None,
                    delete_armed=(
                        current and self._delete_armed_path == block.path
                    ),
                )
            self._cards.append(card)
        if not blocks:
            self._title.set_text("块视图")
