"""Window shell: title bar, body layout, panes and right detail.

The shell owns only geometry and mode switches.  Content pages, dialogs and
data actions stay in their own mixins and are reached through ``self``.
"""

from __future__ import annotations

from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from .graph_view import GraphView  # noqa: E402
from .page_side import PageSide  # noqa: E402


WINDOW_MIN_WIDTH = 1200
WINDOW_MIN_HEIGHT = 680
CENTER_MIN_WIDTH = 560
CENTER_MIN_HEIGHT = 480
LEFT_DEFAULT_WIDTH = 320
RIGHT_DEFAULT_WIDTH = 380
RIGHT_MIN_WIDTH = 300


def preferred_right_width(inner_width: int, desired: int) -> int:
    """Keep the center column usable while honoring a user-selected width."""
    if inner_width <= 0:
        return max(RIGHT_MIN_WIDTH, desired)
    if inner_width <= CENTER_MIN_WIDTH:
        return inner_width
    return max(RIGHT_MIN_WIDTH, min(desired, inner_width - CENTER_MIN_WIDTH))


def preferred_left_width(outer_width: int, desired: int) -> int:
    """Leave room for the center and right panes when the window shrinks."""
    if outer_width <= 0:
        return max(LEFT_DEFAULT_WIDTH, desired)
    limit = max(
        LEFT_DEFAULT_WIDTH,
        outer_width - CENTER_MIN_WIDTH - RIGHT_MIN_WIDTH,
    )
    return min(max(LEFT_DEFAULT_WIDTH, desired), limit)


class ShellMixin:
    """Build and control the outer window shell."""
    def _build_titlebar(self) -> None:
        bar = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.tb_bar = bar
        bar.add_css_class("tb-bar")
        bar.set_position(300)
        bar.set_wide_handle(False)
        bar.set_margin_start(0)
        bar.set_margin_end(4)
        bar.set_margin_top(4)
        bar.set_margin_bottom(0)

        # 兼容旧的 set_text 调用；新布局不再显示面包屑。
        self.crumb = Gtk.Label(xalign=0, ellipsize=3)

        self.tb_left = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.tb_left.set_valign(Gtk.Align.FILL)
        pad = Gtk.Box()
        pad.set_size_request(8, -1)
        self.tb_left.append(pad)
        self.btn_dir = Gtk.ToggleButton(icon_name="folder-symbolic")
        self.btn_dir.add_css_class("flat")
        self.btn_dir.set_tooltip_text("目录页")
        self.btn_dir.set_active(True)
        self.btn_dir.set_can_focus(False)
        self.btn_dir.connect("toggled", lambda b: b.get_active() and self._switch_left("dir"))
        self.tb_left.append(self.btn_dir)
        self.btn_search = Gtk.ToggleButton(icon_name="system-search-symbolic")
        self.btn_search.add_css_class("flat")
        self.btn_search.set_tooltip_text("搜索页")
        self.btn_search.set_can_focus(False)
        self.btn_search.connect("toggled", lambda b: b.get_active() and self._switch_left("search"))
        self.tb_left.append(self.btn_search)
        self.btn_plugin = Gtk.ToggleButton(icon_name="application-x-addon-symbolic")
        self.btn_plugin.add_css_class("flat")
        self.btn_plugin.set_tooltip_text("插件")
        self.btn_plugin.set_can_focus(False)
        self.btn_plugin.connect("toggled", lambda b: b.get_active() and self._switch_left("plugin"))
        self.tb_left.append(self.btn_plugin)
        self.left_title = Gtk.Label(label="目录", xalign=0, ellipsize=3)
        self.left_title.add_css_class("heading")
        self.left_title.set_hexpand(True)
        self.tb_left.append(self.left_title)
        add = Gtk.MenuButton(icon_name="list-add-symbolic")
        add.add_css_class("flat")
        add.set_tooltip_text("添加")
        pop = Gtk.Popover()
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        menu.set_margin_top(6); menu.set_margin_bottom(6)
        menu.set_margin_start(6); menu.set_margin_end(6)
        for label, handler in (
            ("新建标签 / 关系…", lambda: self._add_dialog()),
            ("新建文件", lambda: self._new_file()),
            ("加入文件…", lambda: self._add_file_from_disk()),
            ("新建目录", lambda: self._new_dir()),
            ("导入…", lambda: self._import_dialog()),
            ("添加目录…", lambda: self._add_dir()),
            ("添加虚根目录…", lambda: self._add_virtual_root()),
        ):
            item = Gtk.Button(label=label)
            item.add_css_class("flat")
            item.set_halign(Gtk.Align.FILL)
            item.connect("clicked", lambda _b, h=handler, p=pop: (p.popdown(), h()))
            menu.append(item)
        pop.set_child(menu)
        add.set_popover(pop)
        self.add_button = add
        self.tb_left.append(add)
        bar.set_start_child(self.tb_left)

        mid = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        mid.set_hexpand(True)
        mid.set_margin_start(6)
        self.btn_left = Gtk.Button(icon_name="sidebar-show-symbolic")
        self.btn_left.add_css_class("flat")
        self.btn_left.set_tooltip_text("收起/展开左栏")
        self.btn_left.set_can_focus(False)
        self.btn_left.connect("clicked", lambda _b: self._toggle_left())
        mid.append(self.btn_left)
        self.btn_back = Gtk.Button(icon_name="go-previous-symbolic")
        self.btn_back.add_css_class("flat")
        self.btn_back.set_tooltip_text("后退")
        self.btn_back.set_can_focus(False)
        self.btn_back.set_sensitive(False)
        self.btn_back.connect("clicked", lambda _b: self._go_history(-1))
        mid.append(self.btn_back)
        self.btn_forward = Gtk.Button(icon_name="go-next-symbolic")
        self.btn_forward.add_css_class("flat")
        self.btn_forward.set_tooltip_text("前进")
        self.btn_forward.set_can_focus(False)
        self.btn_forward.set_sensitive(False)
        self.btn_forward.connect("clicked", lambda _b: self._go_history(1))
        mid.append(self.btn_forward)
        self.btn_refresh = Gtk.Button(icon_name="view-refresh-symbolic")
        self.btn_refresh.add_css_class("flat")
        self.btn_refresh.set_tooltip_text("刷新当前标签页")
        self.btn_refresh.set_can_focus(False)
        self.btn_refresh.set_sensitive(False)
        self.btn_refresh.connect("clicked", lambda _b: self._refresh_current_tab())
        mid.append(self.btn_refresh)
        self.tabbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.tabbar.set_valign(Gtk.Align.CENTER)
        tabsw = Gtk.ScrolledWindow()
        tabsw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        tabsw.set_hexpand(True)
        tabsw.set_size_request(120, -1)
        tabsw.set_propagate_natural_width(False)
        tabsw.set_child(self.tabbar)
        mid.append(tabsw)
        self.btn_right = Gtk.ToggleButton(icon_name="sidebar-show-symbolic")
        self.btn_right.add_css_class("flat")
        self.btn_right.set_tooltip_text("收起/展开右栏")
        self.btn_right.set_can_focus(False)
        self.btn_right.connect("toggled", lambda b: self._toggle_right(b.get_active()))
        mid.append(self.btn_right)
        account = Gtk.MenuButton(icon_name="avatar-default-symbolic")
        account.add_css_class("flat")
        account.set_tooltip_text("账户（未登录）")
        account_pop = Gtk.Popover()
        account_label = Gtk.Label(label="账户页暂空（未登录）")
        account_label.set_margin_top(10); account_label.set_margin_bottom(10)
        account_label.set_margin_start(12); account_label.set_margin_end(12)
        account_pop.set_child(account_label)
        account.set_popover(account_pop)
        mid.append(account)
        self.btn_commands = Gtk.Button(icon_name="utilities-terminal-symbolic")
        self.btn_commands.add_css_class("flat")
        self.btn_commands.set_tooltip_text("命令面板 (Ctrl+K)")
        self.btn_commands.set_can_focus(False)
        self.btn_commands.connect("clicked", lambda _b: self._toggle_command_palette())
        mid.append(self.btn_commands)
        gear = Gtk.Button(icon_name="emblem-system-symbolic")
        gear.add_css_class("flat")
        gear.set_tooltip_text("应用设置")
        gear.connect("clicked", lambda _b: self._settings())
        mid.append(gear)
        bar.set_end_child(mid)

        # Keep the window controls outside the pane so they stay reachable
        # even when the title bar's history buttons and tab strip are wide.
        titlebar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        bar.set_hexpand(True)
        titlebar.append(bar)
        controls = Gtk.WindowControls(side=Gtk.PackType.END)
        controls.set_valign(Gtk.Align.CENTER)
        controls.set_margin_end(10)
        titlebar.append(controls)

        handle = Gtk.WindowHandle()
        handle.set_child(titlebar)
        self.set_titlebar(handle)

    # -- 布局 ---------------------------------------------------------
    def _build_body(self) -> None:
        outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_position(LEFT_DEFAULT_WIDTH)
        outer.set_shrink_start_child(False)
        outer.set_resize_start_child(False)
        self.outer = outer
        # Side panes keep their width while the center column absorbs window
        # growth.  Ratios made both sidebars grow together on a resize, which
        # squeezed the content column into an unusably narrow strip.
        self.left_width = LEFT_DEFAULT_WIDTH
        self.right_width = RIGHT_DEFAULT_WIDTH
        self._syncing_panes = False
        self._last_width = 0
        outer.connect("notify::position", self._left_dragged)
        self._syncing_pos = False
        self.tb_bar.connect("notify::position", self._title_bar_dragged)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        left.set_size_request(LEFT_DEFAULT_WIDTH, -1)


        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_vexpand(True)
        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        sw.set_child(self.list)

        self.left_stack = Gtk.Stack()
        self.left_stack.set_vexpand(True)
        dir_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        dir_page.append(sw)
        self.left_stack.add_named(dir_page, "dir")
        self.left_stack.add_named(self._build_search_page(), "search")
        plugin = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        plugin.set_margin_top(10)
        plugin.set_margin_bottom(10)
        plugin.set_margin_start(10)
        plugin.set_margin_end(10)
        self.plugin_page_status = Gtk.Label(xalign=0)
        self.plugin_page_status.add_css_class("dim-label")
        self.plugin_page_status.set_wrap(True)
        plugin.append(self.plugin_page_status)
        plugin_scroll = Gtk.ScrolledWindow()
        plugin_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        plugin_scroll.set_vexpand(True)
        self.plugin_page_list = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=4
        )
        plugin_scroll.set_child(self.plugin_page_list)
        plugin.append(plugin_scroll)
        self.left_stack.add_named(plugin, "plugin")
        left.append(self.left_stack)
        self.status = Gtk.Label(xalign=0)
        self.status.set_margin_start(10)
        self.status.set_margin_end(10)
        self.status.set_margin_top(3)
        self.status.set_margin_bottom(3)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.status.set_max_width_chars(24)
        self.status.add_css_class("status-label")
        self.status.connect(
            "notify::label",
            lambda label, _pspec: label.set_tooltip_text(label.get_text()),
        )
        left.append(self.status)
        outer.set_start_child(left)

        inner = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        inner.set_position(1200)
        inner.set_shrink_start_child(False)
        inner.set_resize_start_child(True)
        inner.set_resize_end_child(False)
        self.inner = inner
        inner.connect("notify::position", self._right_dragged)

        mid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        mid.set_size_request(CENTER_MIN_WIDTH, CENTER_MIN_HEIGHT)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        mid.append(self.stack)
        self._show_blank()
        inner.set_start_child(mid)
        GLib.idle_add(self._sync_title_sections)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right.set_size_request(RIGHT_MIN_WIDTH, -1)
        right.set_visible(False)
        right_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        right_head.set_margin_top(6)
        right_head.set_margin_bottom(6)
        right_head.set_margin_start(8)
        right_head.set_margin_end(8)
        self.right_graph_btn = Gtk.ToggleButton(label="graph view")
        self.right_graph_btn.add_css_class("flat")
        self.right_graph_btn.add_css_class("right-tab")
        self.right_detail_btn = Gtk.ToggleButton(label="详情")
        self.right_detail_btn.add_css_class("flat")
        self.right_detail_btn.add_css_class("right-tab")
        self.right_detail_btn.set_group(self.right_graph_btn)
        right_head.append(self.right_graph_btn)
        right_head.append(self.right_detail_btn)
        right.append(right_head)
        self.right_stack = Gtk.Stack()
        self.right_stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.right_stack.set_vexpand(True)
        self.graph_view = GraphView(on_activate=self._activate_graph_node, config=self.config)
        self.right_stack.add_named(self.graph_view, "graph")
        detail_scroll = Gtk.ScrolledWindow()
        detail_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        detail_scroll.set_vexpand(True)
        self.right_detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        detail_scroll.set_child(self.right_detail)
        self.right_stack.add_named(detail_scroll, "detail")
        right.append(self.right_stack)
        self.right_mode = "graph"
        self._search_section_state = {}
        self.right_stack.set_visible_child_name("graph")
        self.right_graph_btn.set_active(True)
        self.right_graph_btn.connect("toggled", lambda b: b.get_active() and self._set_right_mode("graph"))
        self.right_detail_btn.connect("toggled", lambda b: b.get_active() and self._set_right_mode("detail"))
        self.right_pane = right
        inner.set_end_child(right)
        outer.set_end_child(inner)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.append(outer)
        self.set_child(root)
        self._pointer_down = False
        pointer = Gtk.EventControllerLegacy()
        pointer.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        pointer.connect("event", self._pane_pointer_event)
        self.add_controller(pointer)
        GLib.timeout_add(250, self._watch_window_size)

    def _title_bar_dragged(self, *_args) -> None:
        if getattr(self, "_syncing_pos", False):
            return
        if not self.tb_left.get_visible():
            return
        pos = self.tb_bar.get_position()
        if pos != self.outer.get_position():
            self.outer.set_position(pos)

    def _pane_pointer_event(self, _controller, event) -> bool:
        if event is None:
            return False
        if event.type == Gdk.EventType.BUTTON_PRESS and event.button == 1:
            self._pointer_down = True
        elif event.type == Gdk.EventType.BUTTON_RELEASE and event.button == 1:
            self._pointer_down = False
        return False

    def _left_dragged(self, *_args) -> None:
        if getattr(self, "_syncing_panes", False):
            self._sync_title_sections()
            return
        if not self._pointer_down:
            self._sync_title_sections()
            return
        width = self.outer.get_width()
        if width > 0 and width != self._last_width:
            self._last_width = width
            GLib.idle_add(self._apply_left_width)
            self._sync_title_sections()
            return
        if width > 0 and self.outer.get_start_child().get_visible():
            self.left_width = preferred_left_width(width, self.outer.get_position())
            GLib.idle_add(self._apply_left_width)
        self._sync_title_sections()

    def _right_dragged(self, *_args) -> None:
        pane = getattr(self, "right_pane", None)
        if getattr(self, "_syncing_panes", False) or pane is None or not pane.get_visible():
            return
        if not self._pointer_down:
            return
        inner = self.inner.get_width()
        if inner <= 0:
            return
        self.right_width = preferred_right_width(
            inner, inner - self.inner.get_position()
        )

    def _apply_left_width(self) -> None:
        width = self.outer.get_width()
        if width <= 0 or not self.outer.get_start_child().get_visible():
            return
        position = preferred_left_width(width, self.left_width)
        self._syncing_panes = True
        try:
            self.outer.set_position(position)
        finally:
            self._syncing_panes = False
        self._sync_title_sections()
        self._apply_right_width()

    def _apply_right_width(self) -> bool:
        if not hasattr(self, "right_pane") or not self.right_pane.get_visible():
            return False
        width = self.inner.get_width()
        if width > 0:
            right = preferred_right_width(width, self.right_width)
            position = max(0, width - right)
            self._syncing_panes = True
            try:
                self.inner.set_position(position)
            finally:
                self._syncing_panes = False
        return False

    def _watch_window_size(self) -> bool:
        width = self.get_width()
        if width and abs(width - self._last_width) > 2:
            self._last_width = width
            if not self._syncing_panes:
                self._apply_left_width()
        return True

    def _show_left(self, show: bool) -> None:
        self.outer.get_start_child().set_visible(show)
        if show:
            width = self.outer.get_width()
            position = (
                preferred_left_width(width, self.left_width)
                if width
                else LEFT_DEFAULT_WIDTH
            )
            self._syncing_panes = True
            try:
                self.outer.set_position(position)
            finally:
                self._syncing_panes = False
            self._sync_title_sections()
            GLib.idle_add(self._apply_right_width)
        else:
            self.outer.set_position(0)
            self._sync_title_sections()

    def _toggle_left(self) -> None:
        self._show_left(not self.outer.get_start_child().get_visible())

    def _sync_title_sections(self) -> bool:
        if not hasattr(self, "tb_left"):
            return False
        pane = self.outer.get_start_child()
        show = pane.get_visible() and self.outer.get_position() > 0
        self.tb_left.set_visible(show)
        self._syncing_pos = True
        try:
            self.tb_bar.set_position(max(120, self.outer.get_position()) if show else 0)
        finally:
            self._syncing_pos = False
        return False

    def _toggle_right(self, show: bool) -> None:
        self.right_pane.set_visible(show)
        if show:
            GLib.idle_add(self._apply_right_width)
        else:
            self.inner.set_position(self.inner.get_width())

    def _place_right(self) -> bool:
        return self._apply_right_width()

    def _set_right_mode(self, mode: str) -> None:
        self.right_mode = mode
        self.right_stack.set_visible_child_name("detail" if mode == "detail" else "graph")
        if mode == "detail":
            self._refresh_right_detail()
        else:
            self._refresh_graph()

    def _activate_graph_node(self, node: dict[str, Any]) -> None:
        kind = str(node.get("kind") or "")
        if kind == "tag":
            tag_id = node.get("tag_id")
            if isinstance(tag_id, int):
                self._open_tag(tag_id)
            return
        if kind != "file":
            return
        file_id = node.get("file_id")
        path = node.get("path")
        entry: dict[str, Any] = {
            "kind": "file",
            "registered": True,
            "is_dir": False,
            "name": node.get("label", ""),
            "file_id": file_id,
            "path": path,
            "mime": node.get("mime", ""),
        }
        if path and self._open_quick_entry(entry):
            return
        if isinstance(file_id, int):
            self._open_file(file_id)

    def _open_root_graph(self, tag_id: int, source: str) -> None:
        """Open a standalone graph tab for a virtual/graph directory root."""
        if source not in {"virtual", "graph"}:
            return
        page = GraphView(on_activate=self._activate_graph_node, config=self.config)
        before = len(self.workspace.tabs)
        self._new_tab(
            "关系图",
            f"rootgraph:{source}:{tag_id}",
            page,
            on_refresh=page.refresh,
        )
        if len(self.workspace.tabs) == before:
            return
        # Load only after the page is in the stack; WebKit can drop the first
        # HTML load if it happens before the new page is mapped.
        page.set_root_context(int(tag_id), source)
        tab = self.workspace.current()
        if tab is not None:
            tab["title"] = page.tab_title()
        self._refresh_tabbar()
        self._set_current_graph_spec(
            {"kind": "root", "id": int(tag_id), "source": source}
        )

    def _set_current_graph_spec(self, spec: dict[str, Any] | None) -> None:
        tab = self.workspace.current()
        if tab is None:
            return
        if spec:
            tab["graph_spec"] = spec
        else:
            tab.pop("graph_spec", None)
        if self.right_mode == "graph":
            self._refresh_graph()

    def _current_graph_spec(self) -> dict[str, object] | None:
        tab = self.workspace.current()
        if not tab:
            return None
        graph_spec = tab.get("graph_spec")
        if isinstance(graph_spec, dict):
            return graph_spec
        history = tab.get("history") or []
        index = tab.get("hindex", -1)
        if not (0 <= index < len(history)):
            return None
        spec = history[index]
        return spec if isinstance(spec, dict) else None

    def _refresh_graph(self) -> None:
        if not hasattr(self, "graph_view"):
            return
        spec = self._current_graph_spec()
        if spec is None or spec.get("kind") not in {"file", "tag", "root"}:
            self.graph_view.clear("当前页面没有关系图")
            return
        entity_id = spec.get("id")
        if not isinstance(entity_id, int):
            self.graph_view.clear("当前页面没有关系图")
            return
        if spec.get("kind") == "root":
            source = str(spec.get("source") or "virtual")
            self.graph_view.set_root_context(entity_id, source)
            return
        self.graph_view.set_context(str(spec["kind"]), entity_id)

    def _refresh_right_detail(self) -> None:
        if not hasattr(self, "right_detail"):
            return
        tab = self.workspace.current()
        side = tab.get("side") if tab else None
        cached = getattr(self, "_right_side_widget", None)
        if (
            isinstance(side, PageSide)
            and getattr(self, "_right_side", None) is side
            and cached is not None
            and cached.get_parent() is self.right_detail
        ):
            self._update_right_side(side, cached)
            return
        child = self.right_detail.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.right_detail.remove(child)
            child = nxt
        if side is None:
            self._right_side = None
            self._right_side_widget = None
            hint = Gtk.Label(label="当前内容页没有详情", xalign=0)
            hint.add_css_class("dim-label")
            hint.set_margin_start(10)
            hint.set_margin_top(8)
            self.right_detail.append(hint)
            return
        widget = side.build() if isinstance(side, PageSide) else side()
        self._right_side = side if isinstance(side, PageSide) else None
        self._right_side_widget = widget if isinstance(side, PageSide) else None
        self.right_detail.append(widget)
        if isinstance(side, PageSide):
            self._update_right_side(side, widget)

    def _update_right_side(self, side: PageSide, widget: Gtk.Widget) -> None:
        if side.update is None:
            return
        try:
            side.update(widget)
        except Exception as exc:
            self.status.set_text(f"更新右栏详情失败：{exc}")

    def refresh_plugin_pages(self) -> None:
        """Rebuild the installed-plugin page list from the plugin manager."""
        if not hasattr(self, "plugin_page_list"):
            return
        child = self.plugin_page_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.plugin_page_list.remove(child)
            child = nxt

        manager = getattr(self, "_plugin_manager", None)
        pages = manager.pages.all() if manager is not None else []
        failures = manager.failures if manager is not None else []
        if pages:
            text = f"已安装 {len(pages)} 个插件页面"
            if failures:
                text += f"；{len(failures)} 个插件加载失败"
            self.plugin_page_status.set_text(text)
        elif failures:
            self.plugin_page_status.set_text(
                f"没有可用的插件页面；{len(failures)} 个插件加载失败"
            )
        else:
            self.plugin_page_status.set_text("没有可用的插件页面")

        if not pages:
            empty = Gtk.Label(
                label="把插件安装到当前虚拟环境后，重启 Category 即可在这里打开。",
                xalign=0,
            )
            empty.add_css_class("dim-label")
            empty.set_wrap(True)
            empty.set_margin_top(6)
            self.plugin_page_list.append(empty)

        for spec in pages:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            row.add_css_class("card")
            row.set_margin_top(2)
            row.set_margin_bottom(2)
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.set_hexpand(True)
            title = Gtk.Label(label=spec.title, xalign=0)
            title.add_css_class("heading")
            meta = Gtk.Label(label=spec.plugin_name, xalign=0)
            meta.add_css_class("dim-label")
            text.append(title)
            text.append(meta)
            open_button = Gtk.Button(label="打开")
            open_button.set_tooltip_text(f"打开插件页面：{spec.title}")
            open_button.connect(
                "clicked",
                lambda _button, sid=spec.ident: self._open_plugin_page(sid),
            )
            row.append(text)
            row.append(open_button)
            self.plugin_page_list.append(row)

        for failure in failures:
            label = Gtk.Label(
                label=f"{failure.name}: {failure.error}",
                xalign=0,
            )
            label.add_css_class("dim-label")
            label.set_wrap(True)
            self.plugin_page_list.append(label)

    def _switch_left(self, page: str) -> None:
        if not hasattr(self, "left_stack"):
            return
        if not self.outer.get_start_child().get_visible():
            self._show_left(True)
        if page == "plugin":
            self.refresh_plugin_pages()
        self.left_stack.set_visible_child_name(page)
        self.left_title.set_text({"dir": "目录", "search": "搜索", "plugin": "插件"}.get(page, "目录"))
        self.add_button.set_visible(True)
        self.btn_dir.set_active(page == "dir")
        self.btn_search.set_active(page == "search")
        self.btn_plugin.set_active(page == "plugin")

