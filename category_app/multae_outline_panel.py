"""Sidebar tree for the in-memory ``.multae`` outline.

The tree is a projection of Markdown headings in the body.  It never owns a
second copy of the document: clicking a row navigates, and the create menu
inserts a heading into the editor's text buffer.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango  # noqa: E402

from .multae_outline import Outline, OutlineNode  # noqa: E402


class OutlinePanel(Gtk.Box):
    """Compact, keyboard-accessible heading tree beside the document."""

    def __init__(
        self,
        *,
        on_jump,
        on_create,
        root_title: str = "文档",
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("multae-outline")
        self._on_jump = on_jump
        self._on_create = on_create
        self._root_title = root_title
        self._outline: Outline | None = None
        self._current_path: tuple[int, ...] = ()
        self._collapsed: set[tuple[int, ...]] = set()
        self._rows: dict[tuple[int, ...], Gtk.Button] = {}
        self._add_buttons: dict[str, Gtk.Button] = {}

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        head.add_css_class("multae-outline-head")
        title = Gtk.Label(label="目录", xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        self._count = Gtk.Label(xalign=1)
        self._count.add_css_class("multae-sub")
        self._count.set_hexpand(True)
        head.append(self._count)
        self._add = Gtk.MenuButton()
        self._add.set_icon_name("list-add-symbolic")
        self._add.add_css_class("flat")
        self._add.set_tooltip_text("在目录中新建标题")
        self._add.set_popover(self._build_add_popover())
        head.append(self._add)
        self.append(head)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self._list.add_css_class("multae-outline-list")
        scroller.set_child(self._list)
        self.append(scroller)

        self._status = Gtk.Label(xalign=0)
        self._status.add_css_class("multae-sub")
        self._status.add_css_class("multae-outline-status")
        self._status.set_visible(False)
        self.append(self._status)

    # -- construction --------------------------------------------------
    def _build_add_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        for mode, label in (
            ("child", "新建子节点"),
            ("sibling", "新建同级节点"),
            ("top", "新建一级节点"),
        ):
            button = Gtk.Button(label=label)
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)
            button.connect(
                "clicked", lambda _button, m=mode: self._create(m)
            )
            box.append(button)
            self._add_buttons[mode] = button
        popover.set_child(box)
        return popover

    # -- public API ----------------------------------------------------
    def set_root_title(self, title: str) -> None:
        self._root_title = title or "文档"
        if self._outline is not None:
            self._render()

    def set_outline(self, outline: Outline) -> None:
        self._outline = outline
        self._collapsed = {
            path for path in self._collapsed if outline.find_by_path(path) is not None
        }
        if outline.find_by_path(self._current_path) is None:
            self._current_path = ()
        self._render()

    def set_current(self, node: OutlineNode | None) -> None:
        path = node.path if node is not None else ()
        if self._current_path == path:
            self._update_add_sensitivity()
            return
        if self._outline is not None:
            for parent in _ancestor_paths(path):
                self._collapsed.discard(parent)
        self._current_path = path
        self._update_current_styles()
        self._update_add_sensitivity()

    def current_node(self) -> OutlineNode | None:
        if self._outline is None:
            return None
        return self._outline.find_by_path(self._current_path)

    def set_status(self, text: str) -> None:
        self._status.set_text(text)
        self._status.set_visible(bool(text))

    # -- tree rendering -----------------------------------------------
    def _render(self) -> None:
        child = self._list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._list.remove(child)
            child = nxt
        self._rows.clear()
        if self._outline is None:
            self._count.set_text("")
            return

        self._count.set_text(f"{len(self._outline.nodes)} 个标题")
        self._add_row(self._outline.root, 0)
        if not self._outline.nodes:
            empty = Gtk.Label(label="还没有标题；用 + 新建一级节点", xalign=0)
            empty.add_css_class("multae-hint")
            empty.add_css_class("multae-outline-empty")
            empty.set_wrap(True)
            self._list.append(empty)
        notes: list[str] = []
        if self._outline.truncated:
            notes.append(f"目录超过 {len(self._outline.nodes)} 个节点，已截断")
        if self._outline.skipped:
            notes.append(f"忽略 {self._outline.skipped} 个空标题")
        if self._outline.truncated_titles:
            notes.append(f"截断 {self._outline.truncated_titles} 个过长标题")
        self.set_status("；".join(notes))
        self._update_current_styles()
        self._update_add_sensitivity()

    def _add_row(self, node: OutlineNode, depth: int) -> None:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=1)
        row.add_css_class("multae-outline-row")
        row.set_margin_start(4 + depth * 14)
        row.set_margin_end(4)

        if node.has_children:
            expanded = node.path not in self._collapsed
            toggle = Gtk.Button(label="▾" if expanded else "▸")
            toggle.add_css_class("flat")
            toggle.add_css_class("multae-outline-toggle")
            toggle.set_tooltip_text("收起子节点" if expanded else "展开子节点")
            toggle.connect(
                "clicked", lambda _button, path=node.path: self._toggle(path)
            )
            row.append(toggle)
        else:
            spacer = Gtk.Box()
            spacer.set_size_request(18, -1)
            row.append(spacer)

        label = Gtk.Label(
            label=self._root_title if node.synthetic else node.title,
            xalign=0,
        )
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_hexpand(True)
        button = Gtk.Button()
        button.set_child(label)
        button.add_css_class("flat")
        button.add_css_class("multae-outline-title")
        if node.synthetic:
            button.add_css_class("multae-outline-root")
        button.set_hexpand(True)
        button.set_halign(Gtk.Align.FILL)
        button.set_tooltip_text(
            self._root_title if node.synthetic else (node.title or "未命名标题")
        )
        if node.synthetic:
            button.connect("clicked", lambda _button: self._select_root())
        else:
            button.connect(
                "clicked", lambda _button, item=node: self._jump(item)
            )
        row.append(button)
        self._rows[node.path] = button
        self._list.append(row)

        if node.has_children and node.path not in self._collapsed:
            for child_node in node.children:
                self._add_row(child_node, depth + 1)

    def _toggle(self, path: tuple[int, ...]) -> None:
        if path in self._collapsed:
            self._collapsed.discard(path)
        else:
            self._collapsed.add(path)
        self._render()

    def _select_root(self) -> None:
        self.set_current(None)
        # A synthetic root is a useful target for the create menu, but it has
        # no text offset to scroll to.

    def _jump(self, node: OutlineNode) -> None:
        self.set_current(node)
        self._on_jump(node)

    def _create(self, mode: str) -> None:
        popover = self._add.get_popover()
        if popover is not None:
            popover.popdown()
        self._on_create(mode, self.current_node())

    def _update_current_styles(self) -> None:
        for path, button in self._rows.items():
            if path == self._current_path:
                button.add_css_class("multae-outline-current")
            else:
                button.remove_css_class("multae-outline-current")

    def _update_add_sensitivity(self) -> None:
        current = self.current_node()
        has_heading = current is not None and not current.synthetic
        if "child" in self._add_buttons:
            self._add_buttons["child"].set_sensitive(has_heading)
        if "sibling" in self._add_buttons:
            self._add_buttons["sibling"].set_sensitive(has_heading)
        if "top" in self._add_buttons:
            self._add_buttons["top"].set_sensitive(True)


def _ancestor_paths(path: tuple[int, ...]) -> list[tuple[int, ...]]:
    return [path[:index] for index in range(1, len(path) + 1)]
