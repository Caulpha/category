"""Sidebar tree for the in-memory ``.multae`` outline.

The tree is a projection of Markdown headings in the body.  It never owns a
second copy of the document: clicking a row navigates, and each row's ``+``
inserts a child heading into the editor's text buffer.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango  # noqa: E402

from .multae_outline import MAX_LEVEL, Outline, OutlineNode  # noqa: E402
from .multae_outline_graph import OutlineGraph  # noqa: E402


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
        self._create_buttons: dict[tuple[int, ...], Gtk.Button] = {}

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        head.add_css_class("multae-outline-head")
        title = Gtk.Label(label="目录", xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        self._count = Gtk.Label(xalign=1)
        self._count.add_css_class("multae-sub")
        self._count.set_hexpand(True)
        head.append(self._count)
        self.append(head)

        self._body = Gtk.Stack()
        self._body.set_vexpand(True)
        self._body.set_hexpand(True)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self._list.add_css_class("multae-outline-list")
        scroller.set_child(self._list)
        self._body.add_named(scroller, "tree")
        self._graph = OutlineGraph(root_title=root_title, on_jump=self._graph_jump)
        self._body.add_named(self._graph, "graph")
        self.append(self._body)

        self._status = Gtk.Label(xalign=0)
        self._status.add_css_class("multae-sub")
        self._status.add_css_class("multae-outline-status")
        self._status.set_visible(False)
        self.append(self._status)

    # -- public API ----------------------------------------------------
    def set_root_title(self, title: str) -> None:
        self._root_title = title or "文档"
        self._graph.set_root_title(self._root_title)
        if self._outline is not None:
            self._render()

    def set_outline(self, outline: Outline) -> None:
        self._outline = outline
        self._collapsed = {
            path for path in self._collapsed if outline.find_by_path(path) is not None
        }
        if outline.find_by_path(self._current_path) is None:
            self._current_path = ()
        self._graph.set_outline(outline)
        self._render()

    def set_current(self, node: OutlineNode | None) -> None:
        path = node.path if node is not None else ()
        self._graph.set_current(node)
        if self._current_path == path:
            return
        if self._outline is not None:
            for parent in _ancestor_paths(path):
                self._collapsed.discard(parent)
        self._current_path = path
        self._update_current_styles()

    def current_node(self) -> OutlineNode | None:
        if self._outline is None:
            return None
        return self._outline.find_by_path(self._current_path)

    def set_graph_mode(self, active: bool) -> None:
        self._body.set_visible_child_name("graph" if active else "tree")
        self._graph.set_active(active)

    def graph_mode(self) -> bool:
        return self._body.get_visible_child_name() == "graph"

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
        self._create_buttons.clear()
        if self._outline is None:
            self._count.set_text("")
            return

        self._count.set_text(f"{len(self._outline.nodes)} 个标题")
        self._add_row(self._outline.root, 0)
        if not self._outline.nodes:
            empty = Gtk.Label(label="还没有标题；点击右侧 + 新建标题", xalign=0)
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

        add = Gtk.Button(icon_name="list-add-symbolic")
        add.add_css_class("flat")
        add.add_css_class("multae-outline-add")
        if node.synthetic:
            add.set_tooltip_text("新建一级节点")
        elif node.level >= MAX_LEVEL:
            add.set_tooltip_text("目录层级已达上限")
            add.set_sensitive(False)
        else:
            add.set_tooltip_text(f"在「{node.title}」下新建子节点")
        add.connect("clicked", lambda _button, item=node: self._create_child(item))
        row.append(add)
        self._create_buttons[node.path] = add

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
        # A synthetic root is a useful target for the create buttons, but it
        # has no text offset to scroll to.

    def _jump(self, node: OutlineNode) -> None:
        self.set_current(node)
        self._on_jump(node)

    def _graph_jump(self, node: OutlineNode) -> None:
        if node.synthetic:
            self._select_root()
        else:
            self._jump(node)

    def _create_child(self, node: OutlineNode) -> None:
        self._on_create("child", node)

    def _update_current_styles(self) -> None:
        for path, button in self._rows.items():
            if path == self._current_path:
                button.add_css_class("multae-outline-current")
            else:
                button.remove_css_class("multae-outline-current")


def _ancestor_paths(path: tuple[int, ...]) -> list[tuple[int, ...]]:
    return [path[:index] for index in range(1, len(path) + 1)]
