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
from gi.repository import Gdk, GObject, Gtk, Pango  # noqa: E402

from .multae_blocks import (
    Block,
    BlockTree,
    escape_heading_lines,
    heading_conflicts,
    parse_blocks,
)
from .multae_outline import MAX_LEVEL
from . import diagnostics

MAX_COMPARE_BLOCKS = 3


class _BlockList(Gtk.Box):
    """Indented block tree with expandable branches.

    Rows support right-click actions (add to / remove from the comparison
    columns, delete the block) and drag-and-drop reordering among siblings.
    """

    def __init__(
        self,
        *,
        on_select: Callable[[Block], None],
        on_add_compare: Callable[[Block], None] | None = None,
        on_remove_compare: Callable[[Block], None] | None = None,
        on_delete: Callable[[Block], None] | None = None,
        on_move: Callable[[Block, Block], bool] | None = None,
        on_create_child: Callable[[Block], None] | None = None,
        on_create_top: Callable[[], None] | None = None,
        is_compare: Callable[[Block], bool] | None = None,
        can_add_compare: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._on_select = on_select
        self._on_add_compare = on_add_compare
        self._on_remove_compare = on_remove_compare
        self._on_delete = on_delete
        self._on_move = on_move
        self._on_create_child = on_create_child
        self._on_create_top = on_create_top
        self._is_compare = is_compare or (lambda _block: False)
        self._can_add_compare = can_add_compare or (lambda: True)
        self._collapsed: set[tuple[int, ...]] = set()
        self._current_path: tuple[int, ...] | None = None
        self._blocks: list[Block] = []
        self._create_buttons: dict[tuple[int, ...], Gtk.Button] = {}

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.add_css_class("multae-outline-head")
        title = Gtk.Label(label="块", xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        self._count = Gtk.Label(label="", xalign=0)
        self._count.add_css_class("multae-sub")
        self._count.set_hexpand(True)
        head.append(self._count)
        self._create_top_button = Gtk.Button(icon_name="list-add-symbolic")
        self._create_top_button.add_css_class("flat")
        self._create_top_button.add_css_class("multae-tree-add")
        self._create_top_button.set_tooltip_text("新建一级块")
        self._create_top_button.connect(
            "clicked", lambda _button: self._create_top()
        )
        head.append(self._create_top_button)
        self.append(head)

        self._list = Gtk.ListBox()
        self._list.set_selection_mode(Gtk.SelectionMode.NONE)
        self._list.add_css_class("multae-tree-list")
        self._list.connect("row-activated", self._on_row_activated)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(self._list)
        self.append(scroller)

    def set_document(self, document: BlockTree) -> None:
        self._blocks = document.blocks
        self._create_buttons.clear()
        self._count.set_text(f"{len(self._blocks)} 个块")
        self._render()

    def set_current(self, block: Block | None) -> None:
        self._current_path = block.path if block is not None else None
        self._render()

    def _find(self, path: tuple[int, ...]) -> Block | None:
        for block in self._blocks:
            if block.path == path:
                return block
        return None

    def _create_top(self) -> None:
        if self._on_create_top is not None:
            self._on_create_top()

    def _create_child(self, block: Block) -> None:
        if self._on_create_child is not None:
            self._on_create_child(block)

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
            row.set_tooltip_text("右键：添加/移除对比栏或删除块；拖动：同级移动")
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
            if self._is_compare(block):
                label.add_css_class("multae-tree-compared")
            box.append(label)
            add = Gtk.Button(icon_name="list-add-symbolic")
            add.add_css_class("flat")
            add.add_css_class("multae-tree-add")
            add.set_sensitive(block.level < MAX_LEVEL)
            add.set_tooltip_text(
                "新建子块"
                if block.level < MAX_LEVEL
                else "块层级已达上限"
            )
            add.connect(
                "clicked",
                lambda _button, b=block: self._create_child(b),
            )
            box.append(add)
            self._create_buttons[block.path] = add
            row.set_child(box)
            if block.path == self._current_path:
                row.add_css_class("multae-tree-current")
            self._list.append(row)
            row._block = block  # type: ignore[attr-defined]

            source = Gtk.DragSource()
            source.set_actions(Gdk.DragAction.MOVE)
            source.connect(
                "prepare",
                lambda _source, _x, _y, b=block: Gdk.ContentProvider.new_for_value(
                    ".".join(str(part) for part in b.path)
                ),
            )
            row.add_controller(source)

            target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
            target.connect(
                "drop",
                lambda _target, value, _x, _y, b=block: self._drop_on(value, b),
            )
            row.add_controller(target)

            click = Gtk.GestureClick()
            click.set_button(Gdk.BUTTON_SECONDARY)
            click.connect(
                "pressed",
                lambda _gesture, _n, _x, _y, r=row, b=block: self._show_context(r, b),
            )
            row.add_controller(click)

    def _drop_on(self, value: object, target: Block) -> bool:
        if self._on_move is None or not isinstance(value, str):
            return False
        try:
            path = tuple(int(part) for part in value.split(".") if part)
        except ValueError:
            return False
        source = self._find(path)
        if source is None or source is target:
            return False
        return bool(self._on_move(source, target))

    def _show_context(self, row: Gtk.ListBoxRow, block: Block) -> None:
        previous = getattr(self, "_context_popover", None)
        if previous is not None:
            try:
                previous.popdown()
            except Exception as exc:
                diagnostics.report_exception("_BlockList._show_context", exc, level="debug")
        popover = Gtk.Popover()
        popover.set_parent(row)
        # Keep a strong reference; the Python wrapper would otherwise be
        # collected while the popover is still mapped.
        self._context_popover = popover
        popover.connect("closed", self._on_context_closed)
        popover.set_has_arrow(False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        box.set_margin_start(4)
        box.set_margin_end(4)

        compared = self._is_compare(block)
        add = Gtk.Button(label="添加到对比栏")
        add.add_css_class("flat")
        add.set_halign(Gtk.Align.FILL)
        add.set_sensitive(not compared and self._can_add_compare())
        add.connect(
            "clicked",
            lambda _button: self._run_context(popover, self._on_add_compare, block),
        )
        box.append(add)

        remove = Gtk.Button(label="从对比栏移除")
        remove.add_css_class("flat")
        remove.set_halign(Gtk.Align.FILL)
        remove.set_sensitive(compared)
        remove.connect(
            "clicked",
            lambda _button: self._run_context(
                popover, self._on_remove_compare, block
            ),
        )
        box.append(remove)

        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        delete = Gtk.Button(label="删除块及其子块…")
        delete.add_css_class("flat")
        delete.add_css_class("destructive-action")
        delete.set_halign(Gtk.Align.FILL)
        delete.set_sensitive(self._on_delete is not None)
        delete.connect(
            "clicked",
            lambda _button: self._run_context(popover, self._on_delete, block),
        )
        box.append(delete)
        popover.set_child(box)
        popover.popup()

    def _on_context_closed(self, popover: Gtk.Popover) -> None:
        if getattr(self, "_context_popover", None) is popover:
            self._context_popover = None
        popover.unparent()

    @staticmethod
    def _run_context(
        popover: Gtk.Popover,
        callback: Callable[[Block], None] | None,
        block: Block,
    ) -> None:
        popover.popdown()
        if callback is not None:
            callback(block)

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
        self.set_size_request(300, -1)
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
        apply_button.set_tooltip_text("先写回正文缓冲区；工具栏的保存会直接写盘")
        apply_button.connect("clicked", lambda _button: self.apply())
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

    def values(self) -> tuple[str, str]:
        return self._title.get_text(), self._body_text()

    @property
    def block(self) -> Block:
        return self._block

    def show_errors(self, errors: list[str]) -> None:
        if errors:
            self._error.set_text("\n".join(errors))
            self._error.set_visible(True)
        else:
            self._error.set_visible(False)

    def apply(self) -> list[str]:
        errors = self._on_apply(*self.values())
        self.show_errors(errors)
        return errors


class _BlockCard(Gtk.Box):
    """One rendered block card."""

    def __init__(
        self,
        block: Block,
        *,
        current: bool,
        render_html: Callable[[str], str],
        web_context: WebKit.WebContext | None = None,
        on_select: Callable[[Block], None] | None = None,
        on_edit: Callable[[Block], None] | None = None,
        on_remove: Callable[[Block], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("multae-tree-card")
        if current:
            self.add_css_class("multae-tree-card-current")
        self.set_size_request(180, -1)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_tooltip_text("点击选中该块；拖动卡间分隔条调整宽度")
        self._block = block
        self._edit_button: Gtk.Button | None = None

        def select(*_args) -> None:
            if on_select is not None:
                on_select(block)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.set_margin_start(6)
        head.set_margin_end(8)
        self._depth = Gtk.Label(label=f"#{block.level}", xalign=0)
        self._depth.add_css_class("multae-tree-depth")
        head.append(self._depth)
        if on_edit is not None:
            edit = Gtk.Button(label="✎")
            edit.add_css_class("flat")
            edit.add_css_class("multae-tree-edit")
            edit.set_tooltip_text("编辑当前块（只允许一块处于编辑状态）")
            edit.set_visible(current)
            edit.connect("clicked", lambda _button: on_edit(block))
            head.append(edit)
            self._edit_button = edit
        title = Gtk.Label(label=block.title or "（未命名）", xalign=0)
        title.add_css_class("multae-tree-card-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_hexpand(True)
        if on_select is not None:
            click = Gtk.GestureClick()
            click.set_button(Gdk.BUTTON_PRIMARY)
            click.connect("released", select)
            title.add_controller(click)
        head.append(title)
        if on_remove is not None:
            close = Gtk.Button(label="×")
            close.add_css_class("flat")
            close.add_css_class("multae-tree-close")
            close.set_tooltip_text("从对比栏移除（不删除正文块）")
            close.connect("clicked", lambda _button: on_remove(block))
            head.append(close)
        self.append(head)

        path = Gtk.Label(
            label="根" if not block.path else " / ".join(str(i + 1) for i in block.path),
            xalign=0,
        )
        path.add_css_class("multae-tree-card-path")
        path.set_margin_start(6)
        path.set_margin_end(8)
        if on_select is not None:
            click = Gtk.GestureClick()
            click.set_button(Gdk.BUTTON_PRIMARY)
            click.connect("released", select)
            path.add_controller(click)
        self.append(path)

        try:
            html = render_html(block.body if block.body.strip() else "*（空块）*")
        except Exception as exc:  # pragma: no cover - defensive UI path
            html = f"<pre>无法渲染：{exc}</pre>"
        try:
            import gi as _gi

            _gi.require_version("WebKit", "6.0")
            from gi.repository import WebKit

            view = (
                WebKit.WebView(web_context=web_context)
                if web_context is not None
                else WebKit.WebView()
            )
            view.set_hexpand(True)
            view.set_vexpand(True)
            view.set_size_request(-1, 260)
            if on_select is not None:
                # WebKit consumes pointer events in its own surface, so a GTK
                # gesture on the card never sees clicks inside rendered text.
                # Ask the page to report clicks through a small JS bridge.
                manager = view.get_user_content_manager()
                manager.register_script_message_handler("blockSelect")
                manager.connect(
                    "script-message-received::blockSelect",
                    lambda _manager, _result: select(),
                )
                script = WebKit.UserScript.new(
                    "document.addEventListener('click', function () {"
                    " if (window.webkit && window.webkit.messageHandlers.blockSelect) {"
                    "  window.webkit.messageHandlers.blockSelect.postMessage('select');"
                    " }"
                    " }, true);",
                    WebKit.UserContentInjectedFrames.TOP_FRAME,
                    WebKit.UserScriptInjectionTime.END,
                    None,
                    None,
                )
                manager.add_script(script)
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

    def set_current(self, current: bool) -> None:
        if current:
            self.add_css_class("multae-tree-card-current")
        else:
            self.remove_css_class("multae-tree-card-current")
        if self._edit_button is not None:
            self._edit_button.set_visible(current)


class MultaeTreeView(Gtk.Box):
    """Derived block browser with user-managed comparison columns."""

    def __init__(
        self,
        *,
        render_html: Callable[[str], str],
        web_context: WebKit.WebContext | None = None,
        status: Callable[[str], None] | None = None,
        on_apply: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add_css_class("multae-tree")
        self._render_html = render_html
        self._web_context = web_context
        self._status_callback = status
        self._on_apply = on_apply
        self._document: BlockTree | None = None
        self._selected_path: tuple[int, ...] | None = None
        self._editing_path: tuple[int, ...] | None = None
        self._compare_paths: list[tuple[int, ...]] = []
        self._browse_index = 0
        self._compare_initialized = False
        self._split_positions: list[int] = []
        self._card_widgets: dict[tuple[int, ...], _BlockCard] = {}
        self._undo_stack: list[str] = []
        self._editor: _BlockEditor | None = None

        self._list = _BlockList(
            on_select=self._select_tree,
            on_add_compare=self.add_compare,
            on_remove_compare=self.remove_compare,
            on_delete=self._delete_block,
            on_move=self._move_block_before,
            on_create_child=self._add_child_block,
            on_create_top=self._add_top_block,
            is_compare=lambda block: block.path in self._compare_paths,
            can_add_compare=lambda: len(self._compare_paths) < MAX_COMPARE_BLOCKS,
        )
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
        title_row.set_margin_end(10)
        title_row.set_margin_top(8)
        right.append(title_row)
        self._cards_scroller = Gtk.ScrolledWindow()
        self._cards_scroller.set_policy(
            Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC
        )
        self._cards_scroller.set_vexpand(True)
        self._cards = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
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
        self._split = split
        self.append(split)

    def set_text(self, text: str) -> None:
        document = parse_blocks(text)
        old_selected = self._selected_path
        old_paths = list(self._compare_paths)
        self._document = document
        self._list.set_document(document)

        self._compare_paths = [
            path for path in old_paths if document.find_by_path(path) is not None
        ]
        if document.blocks and not self._compare_paths:
            self._compare_paths = [document.blocks[0].path]
            self._compare_initialized = True

        selected = None
        if old_selected is not None:
            selected = document.find_by_path(old_selected)
        if self._compare_paths:
            if selected is None or selected.path not in self._compare_paths:
                selected = document.find_by_path(self._compare_paths[0])
        elif selected is None and document.blocks:
            selected = document.blocks[0]
        self._select(selected)

    def set_font_size(self, _font_size: int | None = None) -> None:
        # Cards use the same rendered page as the normal preview; the page's
        # setter is applied by the owning MultaeView.  Re-render so individually
        # loaded cards also pick up the requested size.
        self._render_cards()

    def selected_block(self) -> Block | None:
        if self._document is None or self._selected_path is None:
            return None
        return self._document.find_by_path(self._selected_path)

    def save_pending_edit(self) -> list[str]:
        """Sync the active block editor into the document, without closing it."""

        editor = self._editor
        if self._editing_path is None or editor is None:
            return []
        title, body = editor.values()
        if title == editor.block.title and body == editor.block.body:
            return []
        errors = self._apply_block(
            editor.block, title, body, keep_editing=True
        )
        editor.show_errors(errors)
        return errors

    def _status(self, message: str) -> None:
        if self._status_callback is not None:
            self._status_callback(message)

    def _select(self, block: Block | None) -> None:
        new_path = block.path if block is not None else None
        if self._editing_path is not None and self._editing_path != new_path:
            self._editing_path = None
        self._selected_path = new_path
        if new_path is not None and new_path in self._compare_paths:
            self._browse_index = self._compare_paths.index(new_path)
        self._list.set_current(block)
        if block is not None:
            self._title.set_text(
                f"块 {self._index_of(block) + 1} / {len(self._blocks())}"
            )
            self._status(f"已选择块：{block.title}")
        self._render_cards()

    def _select_card(self, block: Block) -> None:
        """Select a card without rebuilding its rendered WebView.

        Clicking a comparison card only moves the highlight.  Re-rendering the
        cards here would reload every embedded page and look like a refresh.
        """

        if self._editing_path is not None:
            return
        self._selected_path = block.path
        self._browse_index = self._compare_paths.index(block.path)
        self._list.set_current(block)
        self._update_compare_title()
        self._status(f"已选择块：{block.title}")
        for path, card in self._card_widgets.items():
            card.set_current(path == self._selected_path)

    def _select_tree(self, block: Block) -> None:
        """Browse *block* in the current comparison column.

        The comparison set always has one current column.  Selecting a block
        already on display makes its column current; selecting any other block
        replaces the current column's content.  Other columns stay untouched.
        """

        self._list.set_current(block)
        self._status(f"已选择块：{block.title}")
        if self._editing_path is not None:
            # Do not discard an in-progress card edit.
            self._list.set_current(self.selected_block())
            return
        self._selected_path = block.path
        if not self._compare_paths:
            self._compare_paths = [block.path]
            self._compare_initialized = True
            self._browse_index = 0
            self._render_cards()
            return
        try:
            self._browse_index = self._compare_paths.index(block.path)
        except ValueError:
            self._browse_index = max(0, min(self._browse_index, len(self._compare_paths) - 1))
            self._compare_paths[self._browse_index] = block.path
            self._render_cards()
            return
        self._update_compare_title()
        for path, card in self._card_widgets.items():
            card.set_current(path == self._selected_path)

    def _update_compare_title(self) -> None:
        if not self._compare_paths:
            self._title.set_text("块视图")
            return
        index = min(max(self._browse_index, 0), len(self._compare_paths) - 1)
        self._title.set_text(
            f"{len(self._compare_paths)} 个对比栏 · 当前 #{index + 1}"
        )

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

    def _apply_block(
        self,
        block: Block,
        title: str,
        body: str,
        *,
        keep_editing: bool = False,
    ) -> list[str]:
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
        changed = rendered != before
        if changed and self._on_apply is not None:
            try:
                self._on_apply(rendered)
            except Exception as exc:
                return [f"应用失败：{exc}"]
        if changed:
            self._remember_undo(before)
        if keep_editing:
            self._list.set_document(document)
            if changed:
                self._status("块修改已同步到正文；保存会写入磁盘")
            return []
        self._editing_path = None
        self.set_text(rendered)
        self._status("块已应用到正文，保存后写入文件")
        return []

    def _remember_undo(self, before: str) -> None:
        self._undo_stack.append(before)
        self._undo_stack = self._undo_stack[-20:]
        self._undo_button.set_visible(True)

    def add_compare(self, block: Block) -> None:
        """Add *block* as a comparison column (maximum three)."""

        if block.path in self._compare_paths:
            self._select(block)
            return
        if len(self._compare_paths) >= MAX_COMPARE_BLOCKS:
            self._status(f"最多并排 {MAX_COMPARE_BLOCKS} 个对比栏")
            return
        self._compare_paths.append(block.path)
        self._compare_initialized = True
        self._select(block)

    def remove_compare(self, block: Block) -> None:
        """Remove a comparison column without touching the document."""

        if block.path not in self._compare_paths:
            return
        self._compare_paths = [p for p in self._compare_paths if p != block.path]
        if self._selected_path == block.path or self._selected_path not in self._compare_paths:
            self._selected_path = (
                self._compare_paths[0] if self._compare_paths else None
            )
        if self._selected_path in self._compare_paths:
            self._browse_index = self._compare_paths.index(self._selected_path)
        else:
            self._browse_index = 0
        self._editing_path = None
        selected = self.selected_block()
        self._list.set_current(selected)
        self._render_cards()
        self._status("已从对比栏移除；正文未修改")

    def _add_child_block(self, block: Block) -> None:
        self._add_block(block)

    def _add_top_block(self) -> None:
        self._add_block(None)

    def _add_block(self, parent: Block | None) -> None:
        document = self._document
        if document is None or self._on_apply is None:
            return
        before = document.render()
        try:
            block = (
                document.add_child(parent)
                if parent is not None
                else document.add_top()
            )
        except ValueError as exc:
            self._status(str(exc))
            return
        rendered = document.render()
        try:
            self._on_apply(rendered)
        except Exception as exc:
            self.set_text(before)
            self._status(f"新建失败：{exc}")
            return
        self._remember_undo(before)
        if block.path not in self._compare_paths:
            if len(self._compare_paths) >= MAX_COMPARE_BLOCKS:
                self._compare_paths[-1] = block.path
            else:
                self._compare_paths.append(block.path)
        self._selected_path = block.path
        self.set_text(rendered)
        self._begin_edit(block)
        self._status("已新建块；修改后保存写入文件")

    def _move_block_before(self, source: Block, target: Block) -> bool:
        document = self._document
        if document is None or self._on_apply is None:
            return False
        if source.parent is not target.parent:
            self._status("只能拖动到同一级的块之间")
            return False
        old_compare = [
            (block.title, block.body, block.level)
            for block in (
                document.find_by_path(path) for path in self._compare_paths
            )
            if block is not None
        ]
        before = document.render()
        if not document.move_before(source, target):
            return False
        rendered = document.render()
        try:
            self._on_apply(rendered)
        except Exception as exc:
            self._status(f"移动失败：{exc}")
            self.set_text(before)
            return False
        self._remember_undo(before)
        self._selected_path = source.path
        self._editing_path = None
        self.set_text(rendered)
        # Paths are positional; remap the comparison columns by block identity
        # so moving a block before a displayed column does not swap its content.
        remapped: list[tuple[int, ...]] = []
        for title, body, level in old_compare:
            for candidate in self._blocks():
                if candidate.path in remapped:
                    continue
                if (
                    candidate.title == title
                    and candidate.body == body
                    and candidate.level == level
                ):
                    remapped.append(candidate.path)
                    break
        if remapped:
            self._compare_paths = remapped
            self._render_cards()
        self._status("块已移动；保存后写入文件")
        return True

    def _delete_block(self, block: Block) -> None:
        document = self._document
        if document is None or self._on_apply is None:
            return
        old_path = block.path
        before = document.render()
        index = self._index_of(block)
        if not document.remove(block):
            return
        rendered = document.render()
        try:
            self._on_apply(rendered)
        except Exception as exc:
            self._status(f"删除失败：{exc}")
            self.set_text(before)
            return
        self._remember_undo(before)
        self._compare_paths = [p for p in self._compare_paths if p != old_path]
        remaining = document.blocks
        selected = remaining[min(index, len(remaining) - 1)] if remaining else None
        self._selected_path = selected.path if selected is not None else None
        self.set_text(rendered)
        self._status("块及其子块已删除；保存后写入文件")

    def undo(self) -> None:
        if not self._undo_stack or self._on_apply is None:
            return
        text = self._undo_stack.pop()
        try:
            self._on_apply(text)
        except Exception as exc:
            self._status(f"撤销失败：{exc}")
            self._undo_stack.append(text)
            return
        self._editing_path = None
        self.set_text(text)
        self._undo_button.set_visible(bool(self._undo_stack))
        self._status("已撤销最近一次块修改")

    def _blocks(self) -> list[Block]:
        return self._document.blocks if self._document is not None else []

    def _index_of(self, block: Block) -> int:
        for index, candidate in enumerate(self._blocks()):
            if candidate is block:
                return index
        return 0

    def _compare_blocks(self) -> list[Block]:
        document = self._document
        if document is None:
            return []
        result: list[Block] = []
        for path in list(self._compare_paths):
            block = document.find_by_path(path)
            if block is None:
                continue
            result.append(block)
        self._compare_paths = [block.path for block in result]
        return result

    def _collect_split_positions(self, widget: Gtk.Widget | None) -> list[int]:
        if widget is None:
            return []
        result: list[int] = []
        if isinstance(widget, Gtk.Paned):
            result.append(max(1, widget.get_position()))
            result.extend(self._collect_split_positions(widget.get_start_child()))
            result.extend(self._collect_split_positions(widget.get_end_child()))
        return result

    def _build_card(self, block: Block) -> Gtk.Widget:
        current = block.path == self._selected_path
        if current and block.path == self._editing_path:
            editor = _BlockEditor(
                block,
                on_apply=lambda title, body, b=block: self._apply_block(b, title, body),
                on_cancel=self._cancel_edit,
            )
            self._editor = editor
            return editor
        editable = self._on_apply is not None
        card = _BlockCard(
            block,
            current=current,
            render_html=self._render_html,
            web_context=self._web_context,
            on_select=self._select_card,
            on_edit=self._begin_edit if editable else None,
            on_remove=self.remove_compare,
        )
        self._card_widgets[block.path] = card
        return card

    def _render_cards(self) -> None:
        self._editor = None
        if self._cards.get_first_child() is not None:
            old_positions = self._collect_split_positions(self._cards.get_first_child())
            if old_positions:
                self._split_positions = old_positions
        self._card_widgets = {}
        child = self._cards.get_first_child()
        while child is not None:
            self._cards.remove(child)
            child = self._cards.get_first_child()

        blocks = self._compare_blocks()
        self._empty.set_visible(not blocks)
        self._cards_scroller.set_visible(bool(blocks))
        if not blocks:
            self._title.set_text("块视图")
            return
        self._update_compare_title()

        def build(index: int) -> Gtk.Widget:
            card = self._build_card(blocks[index])
            if index == len(blocks) - 1:
                return card
            rest = build(index + 1)
            paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            paned.set_wide_handle(True)
            paned.set_start_child(card)
            paned.set_end_child(rest)
            position = 360
            if index < len(self._split_positions):
                position = self._split_positions[index]
            paned.set_position(max(180, position))
            paned.set_resize_start_child(True)
            paned.set_resize_end_child(True)
            paned.set_shrink_start_child(False)
            paned.set_shrink_end_child(False)
            return paned

        self._cards.append(build(0))
