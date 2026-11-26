"""GTK4 窗口（M1）：目录页 + 中栏标签页 + 文件页/标签页。

左栏是目录，中栏是标签页与页面，右栏留空。所有数据都走 service，
界面不写 SQL。
"""

from __future__ import annotations

import copy
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

_TYPELIB_DIR = Path(__file__).resolve().parent / "vendor" / "girepository-1.0"
if _TYPELIB_DIR.is_dir():
    _old_typelib_path = os.environ.get("GI_TYPELIB_PATH")
    os.environ["GI_TYPELIB_PATH"] = str(_TYPELIB_DIR) + (
        os.pathsep + _old_typelib_path if _old_typelib_path else ""
    )

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GLib, Gio, Gdk, GObject, Pango  # noqa: E402

from . import config as cfg  # noqa: E402
from . import actions, db, history, openers, semantic, service  # noqa: E402

GLib.set_prgname("category")

APP_ID = os.environ.get("CATEGORY_GUI_APP_ID", "local.category.dev")


class Window(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="category")
        self.set_default_size(1040, 700)
        self.config = cfg.Config()
        self.history = history.HistoryStore()
        self.current_dir = service.MANAGED_ROOT
        self.expanded: set[str] = {str(service.MANAGED_ROOT.resolve())}
        self.rows: list[Gtk.ListBoxRow] = []
        self.tabs: list[dict[str, Any]] = []
        self.current_tab = -1
        self._page_seq = 0
        self._suppress_select = False
        self.section_open = {"real": True, "virtual": True}

        provider = Gtk.CssProvider()
        provider.load_from_string(
            ".chip { border-radius: 999px; padding: 2px 10px; min-height: 22px; background-color: alpha(currentColor, 0.08); border: 1px solid alpha(currentColor, 0.16); }\n"
            ".tab-chip { border-radius: 8px; border: 1px solid alpha(currentColor, 0.16); background-color: alpha(currentColor, 0.05); padding: 0 2px; margin: 0 2px; }\n"
            ".tab-chip-active { background-color: alpha(currentColor, 0.12); border-color: alpha(currentColor, 0.30); }\n"
            ".tab-close { min-width: 16px; min-height: 16px; padding: 0; }\n"
            ".right-tab { padding: 2px 8px; }\n"
            "paned.tb-bar { border-bottom: 1px solid alpha(currentColor, 0.18); }\n"
            ".candidate-list row { padding: 4px 8px; }\n"
            ".candidate-scroller { border: 1px solid alpha(currentColor, 0.15); border-radius: 6px; background-color: alpha(currentColor, 0.03); }\n"
            ".position-btn { min-height: 22px; padding: 1px 8px; }\n"
            ".position-compact { min-height: 20px; padding: 1px 5px; font-size: 0.86em; }\n"
            ".position-sep { opacity: 0.65; }\n"
            "button.position-btn:checked { background-image: none; background-color: #3584e4; color: #ffffff; }\n"
            "paned.tb-bar > separator { min-width: 1px; min-height: 1px; padding: 0; border: 0; margin: 0; background-color: alpha(currentColor, 0.18); }\n"
            ".semantic-star { font-size: 1.25em; min-width: 26px; padding: 0 4px; }\n"
            ".status-label { font-size: 0.98em; font-weight: 700; }\n"
            ".self-ref { font-weight: 700; color: #3584e4; }\n"
            ".jump-target { font-weight: 700; }\n"
            ".triple-frame { border: 1px solid alpha(currentColor, 0.22); border-radius: 10px; padding: 2px 3px; }\n"
            ".triple-frame entry { border: none; box-shadow: none; background: transparent; }\n"
            "row.kb-tag-hit { background-color: #dbe9fb; color: #000000; }\n"
            "row.kb-tag-hit:selected { background-color: #cfe1fa; color: #000000; }\n"
            ".repeat-folder-mask { background-color: @theme_bg_color; }\n"
            "row.kb-tag-hit .repeat-folder-mask { background-color: #dbe9fb; }\n"
            "row.kb-tag-hit:selected .repeat-folder-mask { background-color: #cfe1fa; }\n"
            "row.kb-tag-hit label, row.kb-tag-hit image, row.kb-tag-hit:selected label, row.kb-tag-hit:selected image { color: #000000; }\n"
            ".match-badge { font-size: 0.82em; padding: 0 5px; border-radius: 4px; background-color: alpha(currentColor, 0.10); }\n"
            ".opener-rank { font-size: 0.82em; padding: 1px 6px; border-radius: 6px; border: 1px solid alpha(currentColor, 0.25); background-color: alpha(currentColor, 0.06); }\n"
            ".opener-row { padding: 2px 4px; border-radius: 5px; }\n"
            ".opener-row:hover { background-color: alpha(currentColor, 0.06); }\n"
            ".opener-add { min-height: 22px; padding: 0; }\n"
            "popover.app-menu { background-color: @theme_bg_color; color: @theme_fg_color; }\n"
            "popover.app-menu button { color: @theme_fg_color; }\n"
            "popover.app-menu button:hover { color: @theme_fg_color; }"
        )
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        self._build_titlebar()
        self._build_body()
        self._shortcut_controller = Gtk.EventControllerKey()
        self._shortcut_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._shortcut_controller.connect("key-pressed", self._on_app_shortcut)
        self.add_controller(self._shortcut_controller)
        self.connect("close-request", self._on_close)
        self.refresh()

    # -- 应用快捷键 ---------------------------------------------------
    def _shortcut_matches(self, action: str, keyval: int, state: int) -> bool:
        shortcuts = self.config.data.get("shortcuts", {})
        raw = shortcuts.get(action) if isinstance(shortcuts, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            return False
        valid, key, mods = Gtk.accelerator_parse(raw.strip())
        if not valid or key == 0:
            return False
        return key == keyval and mods == (state & Gtk.accelerator_get_default_mod_mask())

    def _on_app_shortcut(self, _controller, keyval: int, _keycode: int, state: int) -> bool:
        if self._shortcut_matches("toggle_editor", keyval, state):
            self._run_shortcut("toggle_editor")
            return True
        if self._shortcut_matches("refresh_page", keyval, state):
            self._run_shortcut("refresh_page")
            return True
        return False

    def _run_shortcut(self, action: str) -> None:
        if action == "refresh_page":
            self._refresh_current_tab()
            return
        if action != "toggle_editor":
            return
        if not self.tabs:
            self.status.set_text("当前没有可折叠的编辑页")
            return
        tab = self.tabs[self.current_tab]
        editor = tab.get("editor")
        if editor is not None:
            editor._toggle_source()
        elif tab.get("multae") is not None:
            tab["multae"]._toggle_editor_expanded()
        else:
            self.status.set_text("当前标签页没有可折叠的编辑页")

    # -- 标题栏 -------------------------------------------------------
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
        self.btn_plugin.set_tooltip_text("插件市场")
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
            ("新建目录", lambda: self._new_dir()),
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
        gear = Gtk.Button(icon_name="emblem-system-symbolic")
        gear.add_css_class("flat")
        gear.set_tooltip_text("应用设置")
        gear.connect("clicked", lambda _b: self._settings())
        mid.append(gear)
        mid.append(Gtk.WindowControls(side=Gtk.PackType.END))
        bar.set_end_child(mid)

        handle = Gtk.WindowHandle()
        handle.set_child(bar)
        self.set_titlebar(handle)

    # -- 布局 ---------------------------------------------------------
    def _build_body(self) -> None:
        outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        outer.set_position(300)
        outer.set_shrink_start_child(False)
        outer.set_resize_start_child(False)
        self.outer = outer
        self.left_ratio = 300 / 1040
        self.right_ratio = 300 / 1040
        self._syncing_panes = False
        self._pane_cooldown = 0.0
        self._last_width = 0
        outer.connect("notify::position", self._left_dragged)
        self._syncing_pos = False
        self.tb_bar.connect("notify::position", self._title_bar_dragged)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        left.set_size_request(240, -1)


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
        plugin.set_valign(Gtk.Align.CENTER)
        plugin.set_halign(Gtk.Align.CENTER)
        ptitle = Gtk.Label(label="插件市场")
        ptitle.add_css_class("title-3")
        phint = Gtk.Label(label="暂空")
        phint.add_css_class("dim-label")
        plugin.append(ptitle)
        plugin.append(phint)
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
        inner.set_resize_start_child(False)
        self.inner = inner
        inner.connect("notify::position", self._right_dragged)

        mid = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        mid.set_size_request(360, -1)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        mid.append(self.stack)
        self._show_blank()
        inner.set_start_child(mid)
        GLib.idle_add(self._sync_title_sections)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        right.set_size_request(300, -1)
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
        graph_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        graph_hint = Gtk.Label(label="graph view（预留）", xalign=0)
        graph_hint.add_css_class("heading")
        graph_hint.set_margin_start(10)
        graph_hint.set_margin_end(10)
        graph_page.append(graph_hint)
        graph_note = Gtk.Label(label="将来放静态的关系图：球 + 线，节点坐标用相对值", xalign=0)
        graph_note.add_css_class("dim-label")
        graph_note.set_wrap(True)
        graph_note.set_margin_start(10)
        graph_note.set_margin_end(10)
        graph_page.append(graph_note)
        self.right_stack.add_named(graph_page, "graph")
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

    # -- 目录 ---------------------------------------------------------
    def _root_paths(self) -> list[Path]:
        roots = [service.MANAGED_ROOT.resolve()]
        for item in self.config.data.get("real_roots", []):
            path = Path(item).expanduser().resolve()
            if path not in roots:
                roots.append(path)
        return roots

    def _visible_root_paths(self) -> list[Path]:
        roots: list[Path] = []
        try:
            for entry in sorted(service.MANAGED_ROOT.iterdir(), key=lambda item: item.name.casefold()):
                if entry.name == "default" or entry.is_symlink() or not entry.is_dir():
                    continue
                roots.append(entry.resolve())
        except OSError:
            pass
        for item in self.config.data.get("real_roots", []):
            path = Path(item).expanduser().resolve()
            if path not in roots:
                roots.append(path)
        return roots

    def _root_for_opt(self, path: Path | str) -> Path | None:
        target = Path(path).expanduser().resolve()
        for root in self._root_paths():
            if target == root or root in target.parents:
                return root
        return None

    def _registration_targets(self, path: Path) -> list[tuple[Path, str]]:
        target = path.resolve()
        targets: list[tuple[Path, str]] = []
        for root in self._root_paths():
            try:
                targets.append((root, self._rel_for(target, root)))
            except ValueError:
                continue
        if not targets:
            root = self._root_for(target)
            targets.append((root, self._rel_for(target, root)))
        return targets

    def _rel_for(self, path: Path, root: Path) -> str:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
        return "" if rel == "." else rel.strip("/")

    def _root_for(self, path: Path | str) -> Path:
        target = Path(path).expanduser().resolve()
        for root in self._root_paths():
            if target == root or root in target.parents:
                return root
        return service.MANAGED_ROOT.resolve()

    def refresh(self, path: Path | None = None) -> None:
        self._render_tree()

    def _render_tree(self) -> None:
        self._suppress_select = True
        child = self.list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.list.remove(child)
            child = nxt
        self.rows: list[Gtk.ListBoxRow] = []
        self._section_row("实目录", 0, "real", self._add_dir, on_new=self._new_managed_dir)
        visible_roots = self._visible_root_paths()
        if self.section_open["real"]:
            for root in visible_roots:
                self._render_dir(root, 0)
        vroots = [int(x) for x in self.config.data.get("virtual_roots", [])]
        self._section_row("虚目录", 0, "virtual", self._add_virtual_root)
        if self.section_open["virtual"]:
            for root_id in vroots:
                self._render_virtual(root_id, 0, f"v{root_id}", root_id, None)
        self._suppress_select = False
        self.crumb.set_text("目录")
        expanded = len(self.expanded)
        self.status.set_text(f"{len(visible_roots)} 个根 · 展开 {expanded} 个目录 · {len(self.rows)} 行")

    def _render_dir(self, path: Path, depth: int) -> None:
        key = str(path.resolve())
        row = self._row(
            {
                "name": path.name or str(path),
                "path": str(path),
                "is_dir": True,
                "registered": False,
                "file_id": None,
                "mime": None,
                "tag_count": 0,
            },
            depth,
            dir_open=key in self.expanded,
        )
        self.list.append(row)
        self.rows.append(row)
        if key not in self.expanded:
            return
        try:
            with db.connect() as conn:
                data = service.list_dir(conn, path)
        except Exception as exc:
            note = Gtk.ListBoxRow()
            note.set_activatable(False)
            label = Gtk.Label(label=f"读取失败：{exc}", xalign=0, wrap=True)
            label.add_css_class("dim-label")
            label.set_margin_start(10 + (depth + 1) * 16)
            note.set_child(label)
            self.list.append(note)
            self.rows.append(note)
            return
        entries = sorted(data["entries"], key=lambda e: (not e["is_dir"], e["name"].lower()))
        for entry in entries:
            if entry["is_dir"]:
                if entry.get("is_symlink"):
                    row = self._row(entry, depth + 1)
                    self.list.append(row)
                    self.rows.append(row)
                else:
                    self._render_dir(Path(entry["path"]), depth + 1)
            else:
                row = self._row(entry, depth + 1)
                self.list.append(row)
                self.rows.append(row)

    def _repeat_folder_icon(self) -> Gtk.Widget:
        icon = Gtk.Fixed()
        icon.set_size_request(21, 20)
        back = Gtk.Image.new_from_icon_name("folder-symbolic")
        back.set_pixel_size(16)
        mask = Gtk.Box()
        mask.add_css_class("repeat-folder-mask")
        mask.set_size_request(16, 16)
        front = Gtk.Image.new_from_icon_name("folder-symbolic")
        front.set_pixel_size(16)
        icon.put(back, 0, 4)
        icon.put(mask, 5, 0)
        icon.put(front, 5, 0)
        icon.set_tooltip_text("重复显示的虚目录")
        return icon

    def _row(self, entry: dict[str, Any], depth: int = 0, dir_open: bool = False) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.set_margin_start(10 + depth * 16)
        box.set_margin_end(8)
        box.set_margin_top(3)
        box.set_margin_bottom(3)
        if entry.get("kind") == "vdir":
            icon_name = "folder-open-symbolic" if dir_open else "folder-symbolic"
        elif entry["is_dir"]:
            icon_name = "folder-open-symbolic" if dir_open else "folder-symbolic"
        else:
            icon_name = "text-x-generic-symbolic"
        if entry.get("repeat"):
            box.append(self._repeat_folder_icon())
        else:
            box.append(Gtk.Image.new_from_icon_name(icon_name))
        label = Gtk.Label(label=entry["name"], xalign=0, ellipsize=3)
        label.set_hexpand(True)
        box.append(label)
        if entry.get("kind") == "vdir":
            badge = "虚根" if entry.get("root_id") == entry.get("tag_id") else "虚目录"
        elif entry.get("kind") == "vfile":
            badge = ""
        elif entry["is_dir"]:
            badge = "．" if entry.get("is_symlink") else ""
        elif entry["registered"]:
            badge = f"{entry['tag_count']} 标签"
        else:
            badge = "未登记"
        if badge:
            tag = Gtk.Label(label=badge)
            tag.add_css_class("dim-label")
            box.append(tag)
        if entry["is_dir"] and entry.get("kind") != "vdir":
            target = Path(entry["path"])
            add = Gtk.MenuButton(icon_name="list-add-symbolic")
            add.add_css_class("flat")
            add.set_tooltip_text("添加")
            add.set_can_focus(False)
            pop = Gtk.Popover()
            menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            menu.set_margin_top(6); menu.set_margin_bottom(6)
            menu.set_margin_start(6); menu.set_margin_end(6)
            for label, handler in (
                ("新建文件…", lambda: self._new_file(target)),
                ("新建目录…", lambda: self._new_dir(target)),
            ):
                btn = Gtk.Button(label=label)
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.FILL)
                btn.connect("clicked", lambda _b, h=handler, p=pop: (p.popdown(), h()))
                menu.append(btn)
            pop.set_child(menu)
            add.set_popover(pop)
            box.append(add)
        row.set_child(box)
        row.entry = entry  # type: ignore[attr-defined]

        left = Gtk.GestureClick()
        left.set_button(1)
        def on_left(_gesture, n_press, _x, _y, r=row):
            item = getattr(r, "entry", None)
            if item is None:
                return
            if item.get("repeat"):
                self._highlight_tag(item["tag_id"])
                return
            if item["is_dir"]:
                key = item.get("path_key") if item.get("kind") == "vdir" else str(Path(item["path"]).resolve())
                if item.get("kind") == "vdir":
                    tag_part = str(key).rsplit("/", 1)[-1].lstrip("v")
                    for other in list(self.expanded):
                        if other != key and other.startswith("v") and other.rsplit("/", 1)[-1].lstrip("v") == tag_part:
                            self.expanded.discard(other)
                if key in self.expanded:
                    self.expanded.discard(key)
                else:
                    self.expanded.add(key)
                self._clear_highlights()
                self.refresh()
                return
            if item.get("kind") == "vfile":
                self._highlight_file(item["file_id"])
            else:
                self._clear_highlights()
            state = _gesture.get_current_event_state()
            if n_press == 1 and (state & Gdk.ModifierType.CONTROL_MASK):
                self.list.select_row(r)
                self.open_entry(item, new_tab=True)
                return
            if n_press >= 2:
                self.open_entry(item, new_tab=False)
            else:
                self.list.select_row(r)
        left.connect("released", on_left)
        row.add_controller(left)

        middle = Gtk.GestureClick()
        middle.set_button(2)
        def on_middle(_gesture, _n, _x, _y, r=row):
            item = getattr(r, "entry", None)
            if item is not None and not item["is_dir"]:
                self.open_entry(item, new_tab=True)
        middle.connect("released", on_middle)
        row.add_controller(middle)

        right = Gtk.GestureClick()
        right.set_button(3)
        right.connect("pressed", lambda _g, _n, _x, _y, r=row: self._context_menu(r))
        row.add_controller(right)
        return row



    # -- 搜索页 -------------------------------------------------------
    def _title_bar_dragged(self, *_args) -> None:
        if getattr(self, "_syncing_pos", False):
            return
        if not self.tb_left.get_visible():
            return
        pos = self.tb_bar.get_position()
        if pos != self.outer.get_position():
            self.outer.set_position(pos)

    def _pane_now(self) -> float:
        return GLib.get_monotonic_time() / 1_000_000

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
            GLib.idle_add(self._apply_left_ratio)
            self._sync_title_sections()
            return
        if width > 0 and self.outer.get_start_child().get_visible():
            self.left_ratio = self.outer.get_position() / width
        self._sync_title_sections()

    def _right_dragged(self, *_args) -> None:
        pane = getattr(self, "right_pane", None)
        if getattr(self, "_syncing_panes", False) or pane is None or not pane.get_visible():
            return
        if not self._pointer_down:
            return
        width = self.get_width()
        if width > 0:
            inner = self.inner.get_width()
            self.right_ratio = max(0.0, (inner - self.inner.get_position()) / width)

    def _apply_left_ratio(self) -> None:
        width = self.outer.get_width()
        if width <= 0 or not self.outer.get_start_child().get_visible():
            return
        position = max(240, round(width * self.left_ratio))
        self._pane_cooldown = self._pane_now() + 0.4
        self._syncing_panes = True
        try:
            self.outer.set_position(position)
        finally:
            self._syncing_panes = False
        self._sync_title_sections()
        GLib.idle_add(self._apply_right_ratio)

    def _apply_right_ratio(self) -> bool:
        if not hasattr(self, "right_pane") or not self.right_pane.get_visible():
            return False
        width = self.inner.get_width()
        total = self.get_width()
        if width > 0 and total > 0:
            right = max(240, round(total * self.right_ratio))
            position = max(360, width - right)
            self._pane_cooldown = self._pane_now() + 0.4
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
                self._apply_left_ratio()
        return True

    def _show_left(self, show: bool) -> None:
        self.outer.get_start_child().set_visible(show)
        if show:
            width = self.outer.get_width()
            position = max(240, round(width * self.left_ratio)) if width else 300
            self._syncing_panes = True
            try:
                self.outer.set_position(position)
            finally:
                self._syncing_panes = False
            self._sync_title_sections()
            GLib.idle_add(self._apply_right_ratio)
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
            GLib.idle_add(self._apply_right_ratio)
        else:
            self.inner.set_position(self.inner.get_width())

    def _place_right(self) -> bool:
        return self._apply_right_ratio()

    def _set_right_mode(self, mode: str) -> None:
        self.right_mode = mode
        self.right_stack.set_visible_child_name("detail" if mode == "detail" else "graph")
        if mode == "detail":
            self._refresh_right_detail()

    def _refresh_right_detail(self) -> None:
        if not hasattr(self, "right_detail"):
            return
        child = self.right_detail.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.right_detail.remove(child)
            child = nxt
        tab = self.tabs[self.current_tab] if 0 <= self.current_tab < len(self.tabs) else None
        builder = tab.get("side") if tab else None
        if builder is None:
            hint = Gtk.Label(label="当前内容页没有详情", xalign=0)
            hint.add_css_class("dim-label")
            hint.set_margin_start(10)
            hint.set_margin_top(8)
            self.right_detail.append(hint)
            return
        self.right_detail.append(builder())

    def _switch_left(self, page: str) -> None:
        if not hasattr(self, "left_stack"):
            return
        if not self.outer.get_start_child().get_visible():
            self._show_left(True)
        self.left_stack.set_visible_child_name(page)
        self.left_title.set_text({"dir": "目录", "search": "搜索", "plugin": "插件市场"}.get(page, "目录"))
        self.add_button.set_visible(page == "dir")
        self.btn_dir.set_active(page == "dir")
        self.btn_search.set_active(page == "search")
        self.btn_plugin.set_active(page == "plugin")

    def _build_search_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        page.set_margin_start(8)
        page.set_margin_end(8)
        page.set_margin_top(4)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("搜索…")
        self.search_entry.set_hexpand(True)
        self.search_entry.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, "system-search-symbolic")
        self.search_entry.set_icon_activatable(Gtk.EntryIconPosition.SECONDARY, True)
        self.search_entry.connect(
            "icon-press",
            lambda *_: self._do_search(),
        )
        self.search_entry.connect("activate", lambda *_: self._do_search())
        row.append(self.search_entry)
        self.search_gear = Gtk.ToggleButton(icon_name="emblem-system-symbolic")
        self.search_gear.add_css_class("flat")
        self.search_gear.set_can_focus(False)
        self.search_gear.connect("toggled", lambda b: self.search_config.set_reveal_child(b.get_active()))
        row.append(self.search_gear)
        self._sem_pending = False
        self.semantic_star = self._semantic_star_toggle()
        self.semantic_star.connect("toggled", self._on_semantic_toggled)
        row.append(self.semantic_star)
        self.semantic_spinner = Gtk.Spinner()
        self.semantic_spinner.set_visible(False)
        self.semantic_spinner.set_tooltip_text("语义搜索进行中")
        row.append(self.semantic_spinner)
        page.append(row)
        self._refresh_semantic_state()

        self.search_config = Gtk.Revealer()
        self.search_config.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(4)
        hint = Gtk.Label(label="关系类型", xalign=0)
        box.append(hint)
        sub = Gtk.Label(label="（可多选，结果取或）", xalign=0)
        sub.add_css_class("caption")
        sub.add_css_class("dim-label")
        box.append(sub)
        self.position_buttons: dict[str, Gtk.ToggleButton] = {}
        self._position_active: set[str] = set()

        box.append(
            self._build_position_selector(self.position_buttons, self._position_active)
        )
        self.search_config.set_child(box)
        page.append(self.search_config)

        self.search_nodes: list[dict[str, Any]] = self.config.data.setdefault("search_trees", [])
        ids = [int(n["id"][1:]) for n in self._walk_nodes(self.search_nodes) if str(n.get("id", "")).startswith("n") and n["id"][1:].isdigit()]
        self._node_seq = max(ids, default=0)
        self._assemble_parent_links()
        self.search_expanded: set[str] = set()
        self.current_search_node: dict[str, Any] | None = None
        self.tree_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tree_head = Gtk.Label(label="搜索树", xalign=0)
        tree_head.add_css_class("dim-label")
        page.append(tree_head)
        tree_scroll = Gtk.ScrolledWindow()
        tree_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        tree_scroll.set_vexpand(True)
        tree_scroll.set_child(self.tree_box)
        page.append(tree_scroll)
        self._render_search_tree()
        self._search_root = page
        return page


    # -- 搜索树 -------------------------------------------------------
    def _new_node(self, query: str = "", positions: list[str] | None = None) -> dict[str, Any]:
        self._node_seq = getattr(self, "_node_seq", 0) + 1
        return {"id": f"n{self._node_seq}", "query": query, "positions": positions or [], "children": []}

    def _walk_nodes(self, nodes: list[dict[str, Any]]):
        for node in nodes:
            yield node
            yield from self._walk_nodes(node.get("children", []))

    def _find_parent_list(self, target: dict[str, Any], nodes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]] | None:
        nodes = self.search_nodes if nodes is None else nodes
        if target in nodes:
            return nodes
        for node in nodes:
            found = self._find_parent_list(target, node.get("children", []))
            if found is not None:
                return found
        return None

    def _persistable_nodes(self, nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for node in nodes:
            item = {k: v for k, v in node.items() if not k.startswith("_") and k != "parent_node"}
            item["children"] = self._persistable_nodes(node.get("children", []))
            out.append(item)
        return out

    def _save_search_tree(self) -> None:
        live = self.config.data.get("search_trees", [])
        try:
            self.config.data["search_trees"] = self._persistable_nodes(live)
            self.config.save()
        except Exception as exc:
            self._error(f"搜索树保存失败：{exc}")
        finally:
            self.config.data["search_trees"] = live

    def _render_search_tree(self) -> None:
        child = self.tree_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tree_box.remove(child)
            child = nxt

        def walk(nodes: list[dict[str, Any]], depth: int) -> None:
            for node in nodes:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
                row.set_margin_start(depth * 12)
                children = node.get("children") or []
                if children:
                    open_now = node["id"] in self.search_expanded
                    arrow = Gtk.Button(icon_name="pan-down-symbolic" if open_now else "pan-end-symbolic")
                    arrow.add_css_class("flat")
                    arrow.set_can_focus(False)
                    def toggle(_b, n=node):
                        if n["id"] in self.search_expanded:
                            self.search_expanded.discard(n["id"])
                        else:
                            self.search_expanded.add(n["id"])
                        self._render_search_tree()
                    arrow.connect("clicked", toggle)
                    row.append(arrow)
                else:
                    spacer = Gtk.Box()
                    spacer.set_size_request(26, -1)
                    row.append(spacer)
                label = Gtk.Button(label=node.get("query") or "（空）")
                label.add_css_class("flat")
                label.set_hexpand(True)
                label.set_halign(Gtk.Align.START)
                label.connect("clicked", lambda _b, n=node: self._load_node(n))
                if node is self.current_search_node:
                    label.add_css_class("accent")
                row.append(label)
                for icon, handler, tip in (
                    ("edit-copy-symbolic", lambda _b, n=node: self._fork_node(n), "fork 一份配置"),
                    ("list-add-symbolic", lambda _b, n=node: self._add_child_node(n), "增加子节点"),
                    ("emblem-system-symbolic", None, "配置"),
                ):
                    btn = Gtk.Button(icon_name=icon)
                    btn.add_css_class("flat")
                    btn.set_can_focus(False)
                    btn.set_tooltip_text(tip)
                    if handler is None:
                        btn.connect("clicked", lambda _b, n=node, a=btn: self._node_settings(n, a))
                    else:
                        btn.connect("clicked", handler)
                    row.append(btn)
                right_click = Gtk.GestureClick()
                right_click.set_button(3)
                right_click.connect("pressed", lambda _g, _n, _x, _y, row=row, node=node: self._search_node_menu(node, row))
                row.add_controller(right_click)
                self.tree_box.append(row)
                if children and node["id"] in self.search_expanded:
                    walk(children, depth + 1)

        walk(self.search_nodes, 0)

    def _load_node(self, node: dict[str, Any]) -> None:
        self.current_search_node = node
        self.search_entry.set_text(node.get("query", ""))
        self._apply_positions(node.get("positions", []))
        self._render_search_tree()
        if node.get("query"):
            self._do_search()

    def _fork_node(self, node: dict[str, Any]) -> None:
        def clone(source: dict[str, Any]) -> dict[str, Any]:
            copy = self._new_node(source.get("query", ""), list(source.get("positions", [])))
            copy["children"] = [clone(c) for c in source.get("children", [])]
            return copy

        parent = self._find_parent_list(node)
        if parent is None:
            return
        parent.insert(parent.index(node) + 1, clone(node))
        self._save_search_tree()
        self._render_search_tree()

    def _add_child_node(self, node: dict[str, Any]) -> None:
        node.setdefault("children", []).append(self._new_node())
        self._save_search_tree()
        self._render_search_tree()

    def _search_node_menu(self, node: dict[str, Any], anchor: Gtk.Widget) -> None:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6); box.set_margin_bottom(6)
        box.set_margin_start(8); box.set_margin_end(8)
        children = list(self._walk_nodes(node.get("children", [])))
        label = "删除节点（含子节点）" if children else "删除节点"
        delete = Gtk.Button(label=label)
        delete.add_css_class("flat")
        delete.connect("clicked", lambda _b: (pop.popdown(), self._delete_search_node(node)))
        box.append(delete)
        pop.set_child(box)
        pop.set_parent(anchor)
        pop.connect("closed", lambda p: p.unparent())
        pop.popup()

    def _delete_search_node(self, node: dict[str, Any]) -> None:
        parent = self._find_parent_list(node)
        if parent is None:
            return
        descendants = list(self._walk_nodes(node.get("children", [])))
        current = self.current_search_node
        affects_current = current is node or (current is not None and any(current is item for item in descendants))

        def apply() -> None:
            try:
                parent.remove(node)
            except ValueError:
                return
            for item in [node, *descendants]:
                self.search_expanded.discard(item.get("id", ""))
            if affects_current:
                self.current_search_node = None
                self.status.set_text("搜索节点已删除")
            self._save_search_tree()
            self._render_search_tree()

        if not descendants:
            apply()
            return
        self._confirm(
            "删除搜索节点",
            f"将删除「{node.get('query') or '（空）'}」及其 {len(descendants)} 个子节点。"
            "只删除搜索树里的记录，不影响文件或标签。",
            apply,
            yes="删除",
        )

    def _build_position_selector(
        self,
        buttons: dict[str, Gtk.ToggleButton],
        active: set[str],
        on_change=None,
    ) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        def comp_button(
            kind: str, comp: str, label: str, compact: bool = False
        ) -> Gtk.ToggleButton:
            btn = Gtk.ToggleButton(label=label)
            btn.add_css_class("position-btn")
            if compact:
                btn.add_css_class("position-compact")
            btn.set_tooltip_text(f"点击选择位置「{label}」，再次点击取消")
            key = f"{kind}:{comp}"
            def toggled(b, k=key):
                if b.get_active():
                    active.add(k)
                else:
                    active.discard(k)
                if on_change is not None:
                    on_change()
            btn.connect("toggled", toggled)
            buttons[key] = btn
            return btn

        binary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        binary.set_margin_bottom(2)
        binary.append(comp_button("file_tag", "file", "file"))
        comma = Gtk.Label(label=",")
        binary.append(comma)
        binary.append(comp_button("file_tag", "tag", "tag"))
        box.append(binary)
        for kind, source_label, destination_label in (
            ("file_file_tag", "source file", "destination file"),
            ("tag_tag_tag", "source tag", "destination tag"),
        ):
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            line.set_margin_top(2)
            line.set_halign(Gtk.Align.START)
            line.append(comp_button(kind, "rel", "rel:", compact=True))
            line.append(comp_button(kind, "src", source_label, compact=True))
            arrow = Gtk.Label(label="→")
            arrow.add_css_class("position-sep")
            line.append(arrow)
            line.append(comp_button(kind, "dst", destination_label, compact=True))
            box.append(line)
        quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for label, kinds in (
            ("文件", ("file_tag", "file_file_tag")),
            ("标签", ("file_tag", "tag_tag_tag")),
        ):
            btn = Gtk.Button(label=label)
            btn.add_css_class("flat")
            def activate(_b, ks=kinds):
                for key, button in buttons.items():
                    if key.split(":", 1)[0] in ks:
                        button.set_active(True)
            btn.connect("clicked", activate)
            quick.append(btn)
        box.append(quick)
        return box

    def _node_settings(self, node: dict[str, Any], anchor: Gtk.Widget | None = None) -> None:
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6); box.set_margin_bottom(6)
        box.set_margin_start(8); box.set_margin_end(8)
        buttons: dict[str, Gtk.ToggleButton] = {}
        active: set[str] = set()
        updating = [True]

        def changed():
            if updating[0]:
                return
            node["positions"] = sorted({key.split(":", 1)[0] for key in active})
            self._save_search_tree()

        box.append(self._build_position_selector(buttons, active, changed))
        for raw in node.get("positions", []):
            value = str(raw)
            for key, button in buttons.items():
                if key == value or key.startswith(value + ":"):
                    if key not in active:
                        active.add(key)
                        button.set_active(True)
        updating[0] = False
        pop.set_child(box)
        if anchor is not None:
            pop.set_parent(anchor)
            pop.connect("closed", lambda p: p.unparent())
            pop.popup()

    def _compute_node(self, node: dict[str, Any]) -> dict[str, Any]:
        q = node.get("query", "").strip()
        positions = set(node.get("positions", []))
        with db.connect() as conn:
            basic = service.basic_search(conn, q) if q else {"files": [], "tags": []}
            related = service.relation_search(conn, q, positions) if q and positions else []
        if node.get("parent_node") is not None:
            parent = self._compute_node(node["parent_node"])
            pf = {f["file_id"] for f in parent["basic"]["files"]}
            pt = {t["tag_id"] for t in parent["basic"]["tags"]}
            pr = {(r["kind"], r["id"]) for r in parent["related"]}
            basic = {
                "files": [f for f in basic["files"] if f["file_id"] in pf],
                "tags": [t for t in basic["tags"] if t["tag_id"] in pt],
            }
            related = [r for r in related if (r["kind"], r["id"]) in pr]
        node["_results"] = {"basic": basic, "related": related}
        return node["_results"]

    def _activate_kinds(self, kinds) -> None:
        for key, btn in self.position_buttons.items():
            if key.split(":", 1)[0] in kinds:
                btn.set_active(True)

    def _apply_positions(self, positions) -> None:
        wanted: set[str] = set()
        for raw in positions:
            value = str(raw)
            if ":" in value:
                if value in self.position_buttons:
                    wanted.add(value)
            else:
                for key in self.position_buttons:
                    if key.startswith(value + ":"):
                        wanted.add(key)
        for key, btn in self.position_buttons.items():
            btn.set_active(key in wanted)
        self._position_active.clear()
        self._position_active.update(wanted)

    def _selected_positions(self) -> list[str]:
        kinds = {key.split(":", 1)[0] for key in self._position_active}
        return sorted(kinds)

    def _do_search(self) -> None:
        q = self.search_entry.get_text().strip()
        if not q:
            self.status.set_text("搜索内容为空")
            return
        positions = self._selected_positions()
        node = self.current_search_node
        if node is None:
            node = self._new_node()
            self.search_nodes.append(node)
            self.current_search_node = node
        node["query"] = q
        node["positions"] = positions
        self._assemble_parent_links()
        self._save_search_tree()
        try:
            data = self._compute_node(node)
        except Exception as exc:
            self._error(f"搜索失败：{exc}")
            return
        basic = data["basic"]
        related = data["related"]
        self._render_search_tree()
        self._last_search = {"q": q, "positions": positions, "basic": basic, "related": related}
        if self.semantic_star.get_active():
            self._render_search_results(basic, related, positions, [], pending=True)
            self._start_semantic_search(q)
        else:
            self._render_search_results(basic, related, positions, [])

    def _start_semantic_search(self, query: str) -> None:
        self._semantic_seq = getattr(self, "_semantic_seq", 0) + 1
        seq = self._semantic_seq
        self.semantic_spinner.set_visible(True)
        self.semantic_spinner.start()
        self.status.set_text(f"「{query}」：语义搜索中…（首次加载模型可能较慢，界面仍可操作）")
        config = self.config

        def work() -> None:
            hits: list[dict[str, Any]] = []
            error: str | None = None
            try:
                hits = semantic.search(config, query, config.top_k)
            except semantic.SemanticUnavailable as exc:
                error = f"语义搜索不可用：{exc}"
            except Exception as exc:
                error = f"语义搜索失败：{exc}"
            GLib.idle_add(self._semantic_search_done, seq, query, hits, error)

        threading.Thread(target=work, daemon=True).start()

    def _semantic_search_done(
        self,
        seq: int,
        query: str,
        hits: list[dict[str, Any]],
        error: str | None,
    ) -> bool:
        if seq != getattr(self, "_semantic_seq", 0):
            return False
        self.semantic_spinner.stop()
        self.semantic_spinner.set_visible(False)
        last = getattr(self, "_last_search", None)
        if not last or last.get("q") != query or not self.semantic_star.get_active():
            return False
        if not self._search_tab_current():
            return False
        if error:
            self.status.set_text(error)
            self._render_search_results(last["basic"], last["related"], last["positions"], [])
            return False
        self._render_search_results(last["basic"], last["related"], last["positions"], hits)
        return False

    def _semantic_star_toggle(self) -> Gtk.ToggleButton:
        button = Gtk.ToggleButton(label="☆")
        button.add_css_class("flat")
        button.add_css_class("semantic-star")
        button.set_can_focus(False)
        button.set_tooltip_text("语义搜索：关")

        def update(active: bool) -> None:
            button.set_label("★" if active else "☆")
            button.set_tooltip_text("语义搜索：开" if active else "语义搜索：关")

        button.connect("toggled", lambda b: update(b.get_active()))
        return button

    def _on_semantic_toggled(self, button: Gtk.ToggleButton) -> None:
        if button.get_active():
            if self.search_entry.get_text().strip():
                self._do_search()
            else:
                self.status.set_text("输入内容后开始搜索（已开启语义搜索）")
            return
        self._semantic_seq = getattr(self, "_semantic_seq", 0) + 1
        self.semantic_spinner.stop()
        self.semantic_spinner.set_visible(False)
        last = getattr(self, "_last_search", None)
        if last and self._search_tab_current():
            self._render_search_results(last["basic"], last["related"], last["positions"], [])

    def _merge_file_entries(
        self, files: list[dict[str, Any]], sem_files: list[dict[str, Any]]
    ) -> dict[int, dict[str, Any]]:
        entries: dict[int, dict[str, Any]] = {}
        for f in files:
            fid = int(f["file_id"])
            entry = entries.setdefault(
                fid, {"name": f["original_name"] or f["rel_path"], "badges": []}
            )
            entry["badges"].append("匹配")
        for h in sem_files:
            fid = int(h["id"])
            entry = entries.setdefault(fid, {"name": h.get("text", ""), "badges": []})
            score = h.get("score")
            entry["badges"].append(
                f"语义匹配 {score * 100:.1f}%" if isinstance(score, (int, float)) else "语义匹配"
            )
        return entries

    def _merge_tag_entries(
        self,
        tags_name: list[dict[str, Any]],
        tags_info: list[dict[str, Any]],
        sem_names: list[dict[str, Any]],
        sem_infos: list[dict[str, Any]],
        names: dict[int, str],
    ) -> dict[int, dict[str, Any]]:
        entries: dict[int, dict[str, Any]] = {}

        def add_tag(tid: int, name: str, badge: str) -> None:
            entry = entries.setdefault(int(tid), {"name": name, "badges": []})
            if badge not in entry["badges"]:
                entry["badges"].append(badge)

        for t in tags_name:
            add_tag(t["tag_id"], t["tag_name"], "名称匹配")
        for t in tags_info:
            add_tag(t["tag_id"], t["tag_name"], "备注匹配")
        for h in sem_names:
            tid = int(h["id"])
            score = h.get("score")
            add_tag(
                tid,
                names.get(tid, h.get("text", "")),
                f"名称语义匹配 {score * 100:.1f}%" if isinstance(score, (int, float)) else "名称语义匹配",
            )
        for h in sem_infos:
            tid = int(h["id"])
            score = h.get("score")
            add_tag(
                tid,
                names.get(tid, h.get("text", "")),
                f"备注语义匹配 {score * 100:.1f}%" if isinstance(score, (int, float)) else "备注语义匹配",
            )
        return entries

    def _render_search_results(
        self,
        basic: dict[str, Any],
        related: list[dict[str, Any]],
        positions: list[str],
        semantic_hits: list[dict[str, Any]],
        *,
        pending: bool = False,
    ) -> None:
        target = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        target.set_margin_start(12)
        target.set_margin_end(12)
        target.set_margin_top(8)
        target.set_margin_bottom(10)
        q = self.search_entry.get_text().strip()
        sem_files = [h for h in semantic_hits if h.get("kind") == "file"]
        sem_names = [h for h in semantic_hits if h.get("kind") == "tag_name"]
        sem_infos = [h for h in semantic_hits if h.get("kind") == "tag_info"]
        tag_ids = {int(h["id"]) for h in [*sem_names, *sem_infos]}
        for t in [*basic.get("tags_name", []), *basic.get("tags_info", [])]:
            tag_ids.add(int(t["tag_id"]))
        for item in related:
            if item.get("kind") == "tag":
                tag_ids.add(int(item["id"]))
        names: dict[int, str] = {}
        infos: dict[int, str] = {}
        if tag_ids:
            with db.connect() as conn:
                rows = db.rows(
                    conn,
                    "select tag_id, tag_name, coalesce(tag_info, '') as tag_info "
                    "from category.tag where tag_id = any(%s)",
                    (list(tag_ids),),
                )
            names = {int(row["tag_id"]): row["tag_name"] for row in rows}
            infos = {int(row["tag_id"]): row["tag_info"] for row in rows}

        file_entries = self._merge_file_entries(basic["files"], sem_files)
        tag_entries = self._merge_tag_entries(
            basic.get("tags_name", []),
            basic.get("tags_info", []),
            sem_names,
            sem_infos,
            names,
        )

        for tid, entry in tag_entries.items():
            entry["info"] = infos.get(tid, "")

        def tag_tip(tid: int, name: str) -> str:
            info = infos.get(int(tid), "")
            return f"名称：{name}\n备注：{info or '（无备注）'}"

        def chips(entries: list[tuple], container=None) -> None:
            container = target if container is None else container
            if not entries:
                return
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(8)
            flow.set_column_spacing(4)
            flow.set_row_spacing(4)
            flow.set_margin_start(4)
            flow.set_margin_end(4)
            for entry in entries:
                label, handler = entry[0], entry[1]
                tip = entry[2] if len(entry) > 2 else None
                btn = Gtk.Button(label=label)
                btn.add_css_class("chip")
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                if tip:
                    btn.set_tooltip_text(tip)
                btn.connect("clicked", lambda _b, h=handler: h())
                flow.append(btn)
            container.append(flow)

        def entity_chips(entries: list[tuple], container=None) -> None:
            container = target if container is None else container
            if not entries:
                return
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(8)
            flow.set_column_spacing(4)
            flow.set_row_spacing(4)
            flow.set_margin_start(4)
            flow.set_margin_end(4)
            for entry in entries:
                name, badges, handler = entry[0], entry[1], entry[2]
                tip = entry[3] if len(entry) > 3 else None
                btn = Gtk.Button()
                btn.add_css_class("chip")
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                box.append(Gtk.Label(label=name))
                for badge in badges:
                    label = Gtk.Label(label=badge)
                    label.add_css_class("match-badge")
                    box.append(label)
                btn.set_child(box)
                if tip:
                    btn.set_tooltip_text(tip)
                btn.connect("clicked", lambda _b, h=handler: h())
                flow.append(btn)
            container.append(flow)

        def section(key: str, title: str, count: int, builder) -> None:
            expander = Gtk.Expander()
            label = Gtk.Label(label=title, xalign=0)
            label.add_css_class("heading")
            expander.set_label_widget(label)
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            builder(body)
            expander.set_child(body)
            state = getattr(self, "_search_section_state", {})
            expander.set_expanded(state.get(key, count > 0))
            expander.connect(
                "notify::expanded",
                lambda e, _p, k=key, st=state: st.__setitem__(k, e.get_expanded()),
            )
            target.append(expander)

        section(
            "files",
            f"文件（{len(file_entries)}）",
            len(file_entries),
            lambda body: entity_chips([
                (entry["name"], entry["badges"], lambda fid=int(fid): self._open_file_new_tab(fid), None)
                for fid, entry in file_entries.items()
            ], body),
        )
        section(
            "tags",
            f"标签（{len(tag_entries)}）",
            len(tag_entries),
            lambda body: entity_chips([
                (
                    entry["name"], entry["badges"],
                    lambda tid=int(tid): self._open_tag_new_tab(tid),
                    tag_tip(int(tid), entry["name"]),
                )
                for tid, entry in tag_entries.items()
            ], body),
        )

        order = [("file_tag", "（文件, 标签）"), ("file_file_tag", "（文件, 文件, 标签）"), ("tag_tag_tag", "（标签, 标签, 标签）")]

        def rel_handler(item):
            if item["kind"] == "file":
                return lambda i=int(item["id"]): self._open_file_new_tab(i)
            return lambda i=int(item["id"]): self._open_tag_new_tab(i)

        def rel_entry(item):
            tip = tag_tip(int(item["id"]), item["name"]) if item["kind"] == "tag" else None
            return (f"{item['name']} · {item['detail']}", rel_handler(item), tip)

        if positions:
            groups = [
                (key, label, [item for item in related if item.get("position") == key])
                for key, label in order
            ]
            nonempty = [group for group in groups if group[2]]
            if nonempty:
                for key, label, group in nonempty:
                    section(
                        f"rel:{key}",
                        f"关系 {label}（{len(group)}）",
                        len(group),
                        lambda body, group=group: chips([
                            rel_entry(item) for item in group
                        ], body),
                    )
            else:
                section("rel:none", "关系结果（0）", 0, lambda body: None)
        elif related:
            section(
                "rel:all",
                f"关系结果（{len(related)}）",
                len(related),
                lambda body: chips([
                    rel_entry(item) for item in related
                ], body),
            )

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(target)
        self._show_search_tab(scroller, f"搜索：{q}" if q else "搜索")
        if pending:
            self.status.set_text(
                f"「{q}」：{len(file_entries)} 个文件 · {len(tag_entries)} 个标签 · "
                f"{len(related)} 条关系结果 · 语义搜索中…"
            )
        else:
            self.status.set_text(
                f"「{q}」：{len(file_entries)} 个文件 · {len(tag_entries)} 个标签 · "
                f"{len(related)} 条关系结果 · {len(semantic_hits)} 条语义命中"
            )

    def _schedule_semantic_refresh(self) -> None:
        if getattr(self, "_sem_pending", False):
            return
        if not semantic.status(self.config)["available"]:
            return
        if time.monotonic() < getattr(self, "_semantic_backoff_until", 0.0):
            return
        self._sem_pending = True
        GLib.timeout_add(800, self._semantic_tick)

    def _forget_vectors(self, file_ids=(), tag_ids=()) -> None:
        if not file_ids and not tag_ids:
            return
        if not semantic.status(self.config)["available"]:
            return
        try:
            semantic.remove_entities(self.config, file_ids=list(file_ids), tag_ids=list(tag_ids))
        except Exception as exc:
            self.status.set_text(f"语义索引清理失败：{exc}")

    def _semantic_prune(self) -> None:
        if not semantic.status(self.config)["available"]:
            return
        try:
            with db.connect() as conn:
                tags = service.list_tags(conn)
                files = service.list_files(conn)
            removed = semantic.prune(self.config, tags, files)
        except Exception:
            return
        if removed:
            self.status.set_text(f"语义索引已清理 {removed} 条失效向量")

    def _semantic_tick(self) -> bool:
        self._sem_pending = False
        self._semantic_backfill()
        return False

    def _semantic_backfill(self, *, force: bool = False) -> None:
        st = semantic.status(self.config)
        if not st["available"]:
            self.status.set_text(f"语义搜索不可用：{st['reason']}")
            return
        if getattr(self, "_backfill_running", False):
            return
        if not force and time.monotonic() < getattr(self, "_semantic_backoff_until", 0.0):
            if not getattr(self, "_semantic_last_error", ""):
                self.status.set_text("语义索引上次失败，稍后再试")
            return
        self._backfill_running = True
        self.status.set_text("正在回填语义索引…")
        threading.Thread(target=self._semantic_backfill_worker, daemon=True).start()

    def _semantic_backfill_worker(self) -> None:
        try:
            with db.connect() as conn:
                tags = service.list_tags(conn)
                files = service.list_files(conn)
            semantic.upsert_tags(self.config, tags)
            semantic.upsert_files(self.config, files)
            semantic.prune(self.config, tags, files)
        except semantic.SemanticUnavailable as exc:
            GLib.idle_add(self._semantic_backfill_done, 0, 0, f"语义搜索不可用：{exc}")
        except Exception as exc:
            GLib.idle_add(self._semantic_backfill_done, 0, 0, f"语义索引回填失败：{exc}")
        else:
            GLib.idle_add(self._semantic_backfill_done, len(tags), len(files), None)

    def _semantic_backfill_done(self, tag_count: int, file_count: int, error: str | None) -> bool:
        self._backfill_running = False
        if error:
            self._semantic_last_error = error
            self._semantic_backoff_until = time.monotonic() + 300
            self.status.set_text(f"{error}（5 分钟内不再自动重试）")
            self._refresh_semantic_state()
            return False
        self._semantic_last_error = ""
        self._semantic_backoff_until = 0.0
        self.config.data.setdefault("semantic", {})["indexed"] = True
        try:
            self.config.save()
        except Exception:
            pass
        self.status.set_text(f"语义索引已回填：{tag_count} 个标签 · {file_count} 个文件")
        app = self.get_application()
        pending = getattr(app, "_pending_search", "")
        if pending:
            app._pending_search = ""
            app.demo_search = pending
            app._run_demo_search()
        return False

    def _refresh_semantic_state(self) -> None:
        st = semantic.status(self.config)
        self.semantic_star.set_sensitive(bool(st["available"]))
        error = getattr(self, "_semantic_last_error", "")
        if error:
            self.semantic_star.set_tooltip_text(f"语义搜索：{error}")
        else:
            self.semantic_star.set_tooltip_text(
                "语义搜索" if st["available"] else f"语义搜索不可用：{st['reason']}"
            )
        if not st["available"] and self.semantic_star.get_active():
            self.semantic_star.set_active(False)

    def _assemble_parent_links(self) -> None:
        def walk(nodes: list[dict[str, Any]], parent: dict[str, Any] | None) -> None:
            for node in nodes:
                node["parent_node"] = parent
                walk(node.get("children", []), node)

        walk(self.search_nodes, None)

    # -- 虚目录 -------------------------------------------------------
    def _section_row(self, text: str, depth: int, key: str | None = None, on_add=None, on_new=None) -> None:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        row.set_selectable(False)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        box.set_margin_start(6 + depth * 16)
        box.set_margin_top(6)
        box.set_margin_bottom(2)
        if key is not None:
            arrow = Gtk.Button(label="▾" if self.section_open.get(key, True) else "▸")
            arrow.add_css_class("flat")
            arrow.set_can_focus(False)
            arrow.connect("clicked", lambda _b, k=key: self._toggle_section(k))
            box.append(arrow)
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("heading")
        label.set_hexpand(True)
        box.append(label)
        if on_new is not None:
            new = Gtk.Button(icon_name="folder-new-symbolic")
            new.add_css_class("flat")
            new.set_tooltip_text(f"在 {service.MANAGED_ROOT.name} 目录下新建目录")
            new.set_can_focus(False)
            new.connect("clicked", lambda _b, fn=on_new: fn())
            box.append(new)
        if on_add is not None:
            add = Gtk.Button(icon_name="list-add-symbolic")
            add.add_css_class("flat")
            add.set_tooltip_text(f"添加到{text}")
            add.set_can_focus(False)
            add.connect("clicked", lambda _b, fn=on_add: fn())
            box.append(add)
        row.set_child(box)
        self.list.append(row)
        self.rows.append(row)

    def _toggle_section(self, key: str) -> None:
        self.section_open[key] = not self.section_open.get(key, True)
        self._render_tree()

    def _render_virtual(
        self,
        tag_id: int,
        depth: int,
        path_key: str,
        root_id: int,
        node_id: int | None,
        ancestors: frozenset[int] = frozenset(),
    ) -> None:
        try:
            with db.connect() as conn:
                data = (
                    service.virtual_root(conn, tag_id)
                    if node_id is None
                    else service.virtual_node(conn, root_id, tag_id)
                )
        except Exception as exc:
            self._section_row(f"{tag_id}（读取失败：{exc}）", depth)
            return
        if data is None:
            self._section_row(f"标签 {tag_id} 不存在", depth)
            return
        tag = data["tag"]
        entry = {
            "name": tag["tag_name"],
            "path": "",
            "is_dir": True,
            "kind": "vdir",
            "tag_id": tag_id,
            "root_id": root_id,
            "path_key": path_key,
            "registered": False,
            "file_id": None,
            "mime": None,
            "tag_count": 0,
        }
        entry["repeat"] = tag_id in ancestors
        row = self._row(entry, depth, dir_open=path_key in self.expanded)
        self.list.append(row)
        self.rows.append(row)
        if entry["repeat"] or path_key not in self.expanded:
            return
        for f in data["files"]:
            fentry = {
                "name": f["original_name"] or Path(f["rel_path"]).name,
                "path": str(Path(f["root_key"]) / f["rel_path"]),
                "is_dir": False,
                "kind": "vfile",
                "file_id": f["file_id"],
                "registered": True,
                "mime": f["mime"],
                "tag_count": None,
            }
            frow = self._row(fentry, depth + 1)
            self.list.append(frow)
            self.rows.append(frow)
        for child in data["children"]:
            self._render_virtual(
                child["tag_id"],
                depth + 1,
                f"{path_key}/{child['tag_id']}",
                root_id,
                child["tag_id"],
                ancestors | {tag_id},
            )

    def _similar_tags(self, name: str) -> list[dict[str, Any]]:
        found: dict[int, dict[str, Any]] = {}
        with db.connect() as conn:
            rows = db.rows(
                conn,
                "select tag_id, tag_name, tag_info from category.tag where tag_name ilike %s order by tag_id limit 10",
                (f"%{name}%",),
            )
        for row in rows:
            found[int(row["tag_id"])] = {
                "tag_id": int(row["tag_id"]),
                "tag_name": row["tag_name"],
                "tag_info": row["tag_info"],
                "why": "名称包含",
                "score": None,
            }
        state = semantic.status(self.config)
        if state["available"]:
            try:
                for hit in semantic.search(self.config, name, top_k=10):
                    if hit.get("kind") != "tag":
                        continue
                    tag_id = int(hit["id"])
                    if hit.get("score") is None or hit["score"] < 0.5:
                        continue
                    item = found.setdefault(
                        tag_id,
                        {
                            "tag_id": tag_id,
                            "tag_name": hit.get("name", ""),
                            "tag_info": None,
                            "why": "语义相似",
                            "score": hit["score"],
                        },
                    )
                    if item["score"] is None:
                        item["score"] = hit["score"]
                        item["why"] = "语义相似"
            except Exception:
                pass
        return sorted(found.values(), key=lambda item: (-(item["score"] or 0), item["tag_id"]))

    def _confirm_similar(
        self,
        name: str,
        candidates: list[dict[str, Any]],
        *,
        title: str = "标签重名提醒",
        intro: str | None = None,
        ok_label: str | None = None,
    ) -> bool:
        dialog = Gtk.Dialog(transient_for=self, modal=True, title=title)
        dialog.set_default_size(420, 300)
        bar = Gtk.HeaderBar()
        dialog.set_titlebar(bar)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        exact = any(item["tag_name"] == name for item in candidates)
        if intro:
            text = intro
        elif exact:
            text = f"已存在同名标签「{name}」，继续会直接沿用它。"
        else:
            text = f"已有与「{name}」相近的标签，确认仍要新建吗？"
        label = Gtk.Label(label=text, xalign=0)
        label.set_wrap(True)
        box.append(label)
        listing = Gtk.ListBox()
        listing.add_css_class("boxed-list")
        for item in candidates[:10]:
            text = f"{item['tag_name']} · {item['why']}"
            if item["score"] is not None:
                text += f" · {item['score']:.3f}"
            row = Gtk.ListBoxRow()
            lbl = Gtk.Label(label=text, xalign=0)
            lbl.set_margin_top(4); lbl.set_margin_bottom(4)
            lbl.set_margin_start(6); lbl.set_margin_end(6)
            row.set_child(lbl)
            listing.append(row)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(listing)
        scrolled.set_vexpand(True)
        box.append(scrolled)
        actions_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions_row.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        confirm = Gtk.Button(label=ok_label or ("继续" if exact else "仍然新建"))
        confirm.add_css_class("suggested-action")
        actions_row.append(cancel); actions_row.append(confirm)
        box.append(actions_row)
        dialog.set_child(box)

        loop = GLib.MainLoop()
        result = {"ok": False}
        def finish(ok: bool) -> None:
            result["ok"] = ok
            loop.quit()
        cancel.connect("clicked", lambda _b: finish(False))
        confirm.connect("clicked", lambda _b: finish(True))
        dialog.present()
        loop.run()
        dialog.destroy()
        return result["ok"]

    def _add_virtual_root(self) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="添加虚根目录")
        win.set_default_size(460, 300)
        header = Gtk.HeaderBar()
        win.set_titlebar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.append(Gtk.Label(label="tag（输入后在候选中选择）", xalign=0))
        entry = self._candidate_entry("tag", "输入 tag 名…")
        box.append(entry)
        status = Gtk.Label(label="", xalign=0)
        status.add_css_class("dim-label")
        box.append(status)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        add = Gtk.Button(label="添加")
        add.add_css_class("suggested-action")
        buttons.append(cancel)
        buttons.append(add)
        box.append(buttons)
        win.set_child(box)

        def commit() -> None:
            try:
                tag_id = self._pick_tag(entry)
            except actions.ActionError as exc:
                status.set_text(str(exc))
                return
            if tag_id in self.config.data.get("virtual_roots", []):
                status.set_text("该标签已经是虚根目录")
                return
            try:
                with db.connect() as conn, conn.transaction():
                    actions.ensure_relation(conn, tag_id)
            except Exception as exc:
                status.set_text(f"添加失败：{exc}")
                return
            self.config.add_virtual_root(tag_id)
            try:
                self.config.save()
            except Exception as exc:
                status.set_text(f"配置保存失败：{exc}")
                return
            self.expanded.add(f"v{tag_id}")
            win.close()
            self.refresh()
            self._schedule_semantic_refresh()

        cancel.connect("clicked", lambda _b: win.close())
        add.connect("clicked", lambda _b: commit())
        entry._entry.connect("activate", lambda _e: commit())
        win.present()
        entry._entry.grab_focus()

    def _add_virtual_file(self, root_id: int, tag_id: int) -> None:
        self._form(
            "添加文件到虚目录",
            [("文件名", "")],
            lambda values: self._do_add_virtual_file(root_id, tag_id, values["文件名"]),
        )

    def _do_add_virtual_file(self, root_id: int, tag_id: int, raw: str) -> None:
        name = Path(raw.strip()).name
        if not name:
            return
        service.ensure_managed_dirs()
        path = service.DEFAULT_DIR / name
        if path.exists():
            self._error(f"文件已存在：{path}")
            return
        try:
            path.write_text("")
            with db.connect() as conn, conn.transaction():
                actions.create_file_record(
                    conn,
                    root_key=service.MANAGED_ROOT,
                    rel_path=Path("default") / name,
                    original_name=name,
                    tag_ids=[tag_id],
                )
        except Exception as exc:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            self._error(f"创建文件失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()

    def _rename_virtual(self, tag_id: int, current: str) -> None:
        self._form(
            "重命名标签",
            [("新名称", current)],
            lambda values: self._do_rename_virtual(tag_id, values["新名称"]),
        )

    def _do_rename_virtual(self, tag_id: int, raw: str) -> None:
        name = raw.strip()
        if not name:
            return
        candidates = [c for c in self._similar_tags(name) if int(c["tag_id"]) != tag_id]
        if candidates:
            exact = any(c["tag_name"] == name for c in candidates)
            intro = (
                f"已存在同名标签「{name}」，改名后会出现两个同名标签。"
                if exact
                else f"已有与「{name}」相近的标签，确认要重命名吗？"
            )
            if not self._confirm_similar(
                name, candidates, title="标签重命名提醒", intro=intro, ok_label="仍然重命名"
            ):
                return
        try:
            with db.connect() as conn, conn.transaction():
                db.rows(conn, "update category.tag set tag_name = %s where tag_id = %s", (name, tag_id))
        except Exception as exc:
            self._error(f"重命名失败：{exc}")
            return
        self._invalidate_search_cache()
        self.refresh()
        self._schedule_semantic_refresh()


    def _virtual_move_node(self, entry: dict[str, Any], copy: bool) -> None:
        self._form(
            "复制到虚目录" if copy else "移动到虚目录",
            [("目标虚目录 tag 名", "")],
            lambda values: self._do_virtual_move_node(entry, values["目标虚目录 tag 名"], copy),
        )

    def _do_virtual_move_node(self, entry: dict[str, Any], raw: str, copy: bool) -> None:
        name = raw.strip()
        if not name:
            return
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, name)
        if tag is None:
            self._error(f"找不到标签：{name}")
            return
        parent = int(tag["tag_id"])
        root = int(entry["root_id"])
        node = int(entry["tag_id"])
        work = (
            lambda conn: actions.virtual_copy_node(conn, root, node, parent)
            if copy
            else actions.virtual_move_node(conn, root, node, parent)
        )
        self._run(work, success=("已复制" if copy else "已移动") + f"到：{name}")

    def _virtual_remove_file(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "从虚目录移除",
            f"把 {entry['name']} 从当前虚目录移除（文件与标签都保留）。",
            lambda: self._run(
                lambda conn: actions.remove_tag_from_file(conn, entry["file_id"], entry["tag_id"]),
                success=f"已从虚目录移除：{entry['name']}",
            ),
        )

    def _virtual_transfer(self, entry: dict[str, Any], move: bool) -> None:
        names = []
        with db.connect() as conn:
            for root_id in [int(x) for x in self.config.data.get("virtual_roots", [])]:
                tag = service.get_tag(conn, root_id)
                if tag:
                    names.append(tag["tag_name"])
        self._form(
            "移动到虚目录" if move else "复制到虚目录",
            [("目标虚目录 tag 名", names[0] if names else "")],
            lambda values: self._do_virtual_transfer(entry, values["目标虚目录 tag 名"], move),
        )

    def _do_virtual_transfer(self, entry: dict[str, Any], raw: str, move: bool) -> None:
        name = raw.strip()
        if not name:
            return
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, name)
        if tag is None:
            self._error(f"找不到标签：{name}")
            return
        target = int(tag["tag_id"])
        if target == int(entry["tag_id"]):
            self._error("目标就是当前虚目录")
            return

        def work(conn):
            if move:
                actions.remove_tag_from_file(conn, entry["file_id"], entry["tag_id"])
            actions.add_tag_to_file(conn, entry["file_id"], target)

        self._run(work, success=("已移动" if move else "已复制") + f"：{entry['name']} → {name}")
        self._schedule_semantic_refresh()

    def _highlight_tag(self, tag_id: int) -> None:
        hits = 0
        for row in self.rows:
            entry = getattr(row, "entry", None)
            if not entry:
                continue
            if entry.get("kind") == "vdir" and entry.get("tag_id") == tag_id:
                row.add_css_class("kb-tag-hit")
                hits += 1
            else:
                row.remove_css_class("kb-tag-hit")
        self.status.set_text(f"重复显示的虚目录「{tag_id}」：{hits} 处")

    def _highlight_file(self, file_id: int) -> None:
        hits = 0
        for row in self.rows:
            entry = getattr(row, "entry", None)
            if not entry:
                continue
            if entry.get("kind") == "vfile" and entry.get("file_id") == file_id:
                row.add_css_class("kb-tag-hit")
                hits += 1
            else:
                row.remove_css_class("kb-tag-hit")
        if hits > 1:
            self.status.set_text(f"同一文件出现在 {hits} 个虚目录位置")

    def _clear_highlights(self) -> None:
        for row in self.rows:
            row.remove_css_class("kb-tag-hit")

    def _unhook_virtual(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "注销虚目录",
            f"只解除「{entry['name']}」与父目录的挂接；标签与文件都保留。",
            lambda: self._do_unhook_virtual(entry),
        )

    def _do_unhook_virtual(self, entry: dict[str, Any]) -> None:
        root = int(entry["root_id"])
        node = int(entry["tag_id"])
        try:
            with db.connect() as conn, conn.transaction():
                rows = db.rows(
                    conn,
                    "select src from category.tag_rel where dst = %s and rel = %s",
                    (node, root),
                )
                parents = {int(r["src"]) for r in rows}
                if len(parents) != 1:
                    raise actions.ActionError("该虚目录有多个父目录，不能直接注销")
                db.rows(
                    conn,
                    "delete from category.tag_rel where src = %s and dst = %s and rel = %s",
                    (next(iter(parents)), node, root),
                )
        except Exception as exc:
            self._error(f"注销失败：{exc}")
            return
        self._invalidate_search_cache()
        self.refresh()
        self.status.set_text(f"已解除挂接：{entry['name']}")

    def _delete_virtual_tag(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "删除标签",
            f"会删除标签「{entry['name']}」及其所有挂接与关系边；磁盘文件保留。\n"
            "其他虚目录里使用这个标签的位置也会一起消失。",
            lambda: self._do_delete_virtual_tag(entry),
        )

    def _do_delete_virtual_tag(self, entry: dict[str, Any]) -> None:
        tag_id = int(entry["tag_id"])
        try:
            with db.connect() as conn, conn.transaction():
                db.rows(conn, "delete from category.tag where tag_id = %s", (tag_id,))
        except Exception as exc:
            self._error(f"删除失败：{exc}")
            return
        self._forget_vectors(tag_ids=[tag_id])
        if entry.get("root_id") == tag_id:
            roots = [int(x) for x in self.config.data.get("virtual_roots", []) if int(x) != tag_id]
            self.config.data["virtual_roots"] = roots
            try:
                self.config.save()
            except Exception:
                pass
        self._invalidate_search_cache()
        self.refresh()
        self.status.set_text(f"已删除标签：{entry['name']}")

    def _delete_virtual(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "删除虚目录",
            f"「{entry['name']}」及其虚子树中的挂接与关系会被删除，磁盘文件保留。",
            lambda: self._do_delete_virtual(entry),
        )

    def _do_delete_virtual(self, entry: dict[str, Any]) -> None:
        try:
            with db.connect() as conn, conn.transaction():
                n = actions.virtual_delete(conn, entry["root_id"], entry["tag_id"])
        except Exception as exc:
            self._error(f"删除失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()
        self.status.set_text(f"已删除虚目录节点 {n} 个")

    def _extract_virtual(self, entry: dict[str, Any]) -> None:
        self._confirm(
            "抽出虚目录",
            f"「{entry['name']}」的文件与子目录会改挂到父目录，原 tag 保留为空。",
            lambda: self._do_extract_virtual(entry),
        )

    def _do_extract_virtual(self, entry: dict[str, Any]) -> None:
        try:
            with db.connect() as conn, conn.transaction():
                n = actions.virtual_extract(conn, entry["root_id"], entry["tag_id"])
        except Exception as exc:
            self._error(f"抽出失败：{exc}")
            return
        self.refresh()
        self._schedule_semantic_refresh()
        self.status.set_text(f"已抽出虚目录节点 {n} 个")

    def _remove_virtual_root(self, tag_id: int) -> None:
        self.config.remove_virtual_root(tag_id)
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
        self.expanded.discard(f"v{tag_id}")
        self.refresh()

    def _add_virtual_child(self, root_id: int, parent_id: int) -> None:
        self._form(
            "添加虚子目录",
            [("tag 名", "")],
            lambda values: self._do_add_virtual_child(root_id, parent_id, values["tag 名"]),
        )

    def _do_add_virtual_child(self, root_id: int, parent_id: int, raw: str) -> None:
        name = raw.strip()
        if not name:
            return
        candidates = self._similar_tags(name)
        if candidates and not self._confirm_similar(name, candidates):
            return
        try:
            with db.connect() as conn, conn.transaction():
                tag = actions.find_tag_by_name(conn, name)
                tag_id = tag["tag_id"] if tag else actions.create_tag(conn, name)
                actions.ensure_relation(conn, root_id)
                actions.add_tag_edge(conn, parent_id, tag_id, root_id)
        except Exception as exc:
            self._error(f"添加虚子目录失败：{exc}")
            return
        self.refresh()

    def _on_row_selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None or self._suppress_select:
            return
        entry = getattr(row, "entry", None)
        if entry is None:
            return
        self.open_entry(entry, new_tab=False)

    def _on_row_activated(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
        entry = getattr(row, "entry", None)
        if entry is not None:
            self.open_entry(entry, new_tab=True)

    def _set_status(self, data: dict[str, Any]) -> None:
        error = data.get("error")
        if error:
            self.status.set_text(error)
            return
        dirs = sum(1 for e in data["entries"] if e["is_dir"])
        files = len(data["entries"]) - dirs
        self.status.set_text(f"{dirs} 个目录 · {files} 个文件 · {data['root']}")

    # -- 标签页 -------------------------------------------------------
    def _show_blank(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        title = Gtk.Label(label="空白")
        title.add_css_class("title-2")
        hint = Gtk.Label(label="从左侧选择一个目录或文件")
        hint.add_css_class("dim-label")
        box.append(title)
        box.append(hint)
        self.stack.add_named(box, "blank")
        self.stack.set_visible_child_name("blank")

    def _unique_name(self) -> str:
        self._page_seq += 1
        return f"page-{self._page_seq}"

    def _new_tab(
        self,
        title: str,
        key: str,
        page: Gtk.Widget,
        spec: dict[str, Any] | None = None,
        side: Callable[[], Gtk.Widget] | None = None,
    ) -> None:
        if len(self.tabs) >= 15:
            self.status.set_text("标签页已达上限（15），请先关闭一个")
            return
        name = self._unique_name()
        self.stack.add_named(page, name)
        self.tabs.append(
            {
                "title": title,
                "key": key,
                "page": page,
                "name": name,
                "history": [spec] if spec else [],
                "hindex": 0 if spec else -1,
                "side": side,
            }
        )
        self.current_tab = len(self.tabs) - 1
        self.stack.set_visible_child_name(name)
        self._refresh_tabbar()

    def _replace_current(
        self,
        title: str,
        key: str,
        page: Gtk.Widget,
        spec: dict[str, Any] | None = None,
        record: bool = True,
        side: Callable[[], Gtk.Widget] | None = None,
    ) -> None:
        if self.current_tab < 0:
            self._new_tab(title, key, page, spec=spec, side=side)
            return
        tab = self.tabs[self.current_tab]
        # A tab can be reused for the file/tag metadata page after it held a
        # Carpe or Multae editor.  Drop the old page bookkeeping; otherwise
        # _open_editor()/_open_multae() find this tab by its stale path,
        # "switch" to the tab it is already showing, and appear to do nothing.
        for stale in ("editor", "editor_path", "multae", "multae_path"):
            tab.pop(stale, None)
        old = tab["page"]
        name = self._unique_name()
        self.stack.add_named(page, name)
        if old.get_parent() is self.stack:
            self.stack.remove(old)
        self.stack.set_visible_child_name(name)
        tab.update({"title": title, "key": key, "page": page, "name": name, "side": side})
        if record and spec is not None:
            tab["history"] = tab["history"][: tab["hindex"] + 1] + [spec]
            tab["hindex"] = len(tab["history"]) - 1
        self._refresh_tabbar()

    def _refresh_tabbar(self) -> None:
        tab = self.tabs[self.current_tab] if 0 <= self.current_tab < len(self.tabs) else None
        self.btn_back.set_sensitive(bool(tab and tab["hindex"] > 0))
        self.btn_forward.set_sensitive(bool(tab and tab["hindex"] + 1 < len(tab["history"])))
        self.btn_refresh.set_sensitive(tab is not None)
        child = self.tabbar.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.tabbar.remove(child)
            child = nxt
        for index, tab in enumerate(self.tabs):
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            box.add_css_class("tab-chip")
            if index == self.current_tab:
                box.add_css_class("tab-chip-active")
            btn = Gtk.Button(label=tab["title"])
            btn.add_css_class("flat")
            if btn.get_child() is not None:
                btn.get_child().set_ellipsize(3)
                btn.get_child().set_max_width_chars(14)
            btn.connect("clicked", lambda _b, i=index: self._switch_tab(i))
            box.append(btn)
            close = Gtk.Button(icon_name="window-close-symbolic")
            close.add_css_class("flat")
            close.add_css_class("tab-close")
            close.set_tooltip_text("关闭")
            close.connect("clicked", lambda _b, i=index: self._close_tab(i))
            box.append(close)
            self.tabbar.append(box)
        if getattr(self, "right_mode", "graph") == "detail" and hasattr(self, "right_detail"):
            self._refresh_right_detail()

    def _switch_tab(self, index: int) -> None:
        if not (0 <= index < len(self.tabs)):
            return
        self.current_tab = index
        self.stack.set_visible_child_name(self.tabs[index]["name"])
        self._refresh_tabbar()

    def _close_tab(self, index: int) -> None:
        if not (0 <= index < len(self.tabs)):
            return
        tab = self.tabs[index]
        page = tab.get("editor") or tab.get("multae")
        if page is not None and getattr(page, "dirty", False):
            name = getattr(page, "path", "文件")
            if tab.get("multae") is not None:
                message = f"{name} 还有未保存的正文或资源池修改。关闭会丢弃这些修改。"
            else:
                message = f"{name} 还有未保存的修改。关闭会丢弃这些修改（草稿仍可恢复）。"
            self._confirm(
                "未保存的修改",
                message,
                lambda: self._close_tab_now(index),
                yes="放弃并关闭",
            )
            return
        self._close_tab_now(index)

    def _close_tab_now(self, index: int) -> None:
        if not (0 <= index < len(self.tabs)):
            return
        tab = self.tabs.pop(index)
        page = tab["page"]
        if page.get_parent() is self.stack:
            self.stack.remove(page)
        if not self.tabs:
            self.current_tab = -1
            self.stack.set_visible_child_name("blank")
        else:
            self.current_tab = min(index, len(self.tabs) - 1)
            self.stack.set_visible_child_name(self.tabs[self.current_tab]["name"])
        self._refresh_tabbar()

    # -- 页面 ---------------------------------------------------------
    def _reload_file_view(self, file_id: int) -> None:
        title, page, side = self._spec_page({"kind": "file", "id": file_id})
        self._replace_current(title, f"file:{file_id}", page, record=False, side=side)
        self._refresh_right_detail()

    def _reload_tag_view(self, tag_id: int) -> None:
        title, page, side = self._spec_page({"kind": "tag", "id": tag_id})
        self._replace_current(title, f"tag:{tag_id}", page, record=False, side=side)
        self._refresh_right_detail()

    def _spec_page(self, spec: dict[str, Any]) -> tuple[str, Gtk.Widget, Callable[[], Gtk.Widget] | None]:
        kind = spec.get("kind")
        if kind == "file":
            file_id = int(spec["id"])
            with db.connect() as conn:
                data = service.file_page(conn, file_id)
            title = (data["file"]["original_name"] if data else None) or f"文件 {file_id}"
            built = self._file_page(file_id)
            page, side = built if isinstance(built, tuple) else (built, None)
            return title, page, side
        if kind == "tag":
            tag_id = int(spec["id"])
            with db.connect() as conn:
                tag = service.get_tag(conn, tag_id)
            title = tag["tag_name"] if tag else f"标签 {tag_id}"
            built = self._tag_page(tag_id)
            page, side = built if isinstance(built, tuple) else (built, None)
            return title, page, side
        title = str(spec.get("title") or spec.get("path") or "文件")
        return title, self._plain_page(
            title,
            ["未登记", f"路径：{spec.get('path', '')}", "这个文件还没有进入数据库。"],
        ), None

    def _navigate_to(self, spec: dict[str, Any], new_tab: bool) -> None:
        title, page, side = self._spec_page(spec)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        if new_tab or self.current_tab < 0:
            self._new_tab(title, key, page, spec=spec, side=side)
        else:
            self._replace_current(title, key, page, spec=spec, side=side)

    def _refresh_current_tab(self) -> None:
        if not (0 <= self.current_tab < len(self.tabs)):
            return
        tab = self.tabs[self.current_tab]
        editor = tab.get("editor")
        multae = tab.get("multae")
        if editor is not None:
            editor.reload(force=False)
            self._refresh_tabbar()
            return
        if multae is not None:
            if getattr(multae, "dirty", False):
                self.status.set_text("有未保存修改，未刷新当前标签页")
            elif getattr(multae, "_busy", False):
                self.status.set_text("正在处理大体积数据，暂不刷新")
            else:
                refreshed = multae.reload_if_changed(force=True)
                self.status.set_text("已刷新当前标签页" if refreshed else "当前标签页没有可刷新的内容")
            self._refresh_tabbar()
            return
        if tab.get("search"):
            self._do_search()
            return
        if tab.get("key") == "settings":
            page = self._settings_page()
            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroller.set_child(page)
            self._replace_current("设置", "settings", scroller, record=False)
            self.status.set_text("已刷新当前标签页")
            return
        history = tab.get("history") or []
        index = tab.get("hindex", -1)
        if 0 <= index < len(history) and history[index]:
            spec = history[index]
            title, page, side = self._spec_page(spec)
            key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
            self._replace_current(title, key, page, record=False, side=side)
            self.status.set_text("已刷新当前标签页")
            return
        self.status.set_text("当前标签页没有可刷新的内容")

    def _go_history(self, delta: int) -> None:
        if not (0 <= self.current_tab < len(self.tabs)):
            return
        tab = self.tabs[self.current_tab]
        index = tab["hindex"] + delta
        if not (0 <= index < len(tab["history"])):
            return
        tab["hindex"] = index
        spec = tab["history"][index]
        title, page, side = self._spec_page(spec)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        self._replace_current(title, key, page, record=False, side=side)

    def _entry_mime(self, entry: dict[str, Any]) -> str:
        mime = str(entry.get("mime") or "").strip()
        if mime:
            return mime
        try:
            return Gio.content_type_guess(str(entry.get("path", "")), None)[0] or ""
        except Exception:
            return ""

    def _quick_target_for_entry(self, entry: dict[str, Any]) -> str | None:
        path = entry.get("path")
        if not path:
            return None
        match = self.config.quick_opener_for(
            self._entry_mime(entry), Path(str(path)).suffix
        )
        return match.get("builtin") if match else None

    def _open_quick_entry(self, entry: dict[str, Any]) -> bool:
        target = self._quick_target_for_entry(entry)
        if target is None:
            return False
        path = Path(entry["path"])
        if target == "multae":
            self._open_multae(path)
        elif target == "carpe":
            self._open_editor(path)
        elif target == "external":
            self._open_external(path, self._entry_mime(entry))
        else:
            return False
        return True

    def _open_content_entry(self, entry: dict[str, Any], new_tab: bool) -> None:
        if entry.get("kind") == "vfile" or entry.get("registered"):
            spec: dict[str, Any] = {"kind": "file", "id": entry["file_id"]}
        else:
            spec = {"kind": "unregistered", "path": entry["path"], "title": entry["name"]}
        self._navigate_to(spec, new_tab)

    def open_entry(self, entry: dict[str, Any], new_tab: bool) -> None:
        if entry["is_dir"]:
            return
        # A configured quick opener makes a plain click land in Carpe/Multae
        # instead of the metadata page.  The context menu keeps the metadata
        # page and the external-program path reachable.
        if self._open_quick_entry(entry):
            return
        self._open_content_entry(entry, new_tab)

    def _plain_page(self, title: str, lines: list[str]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("title-2")
        box.append(heading)
        for line in lines:
            label = Gtk.Label(label=line, xalign=0, wrap=True)
            box.append(label)
        return box

    def _title_entry(self, text: str, submit) -> Gtk.Entry:
        entry = Gtk.Entry(text=text or "")
        entry.set_width_chars(max(16, min(48, len(text or "") + 2)))
        entry.set_max_width_chars(60)
        entry.add_css_class("title-2")
        entry.set_tooltip_text("按回车或 Ctrl+S 提交")
        entry.connect("activate", lambda *_: submit())
        ctrl = Gtk.EventControllerKey()

        def on_key(_c, keyval, _code, state):
            if (state & Gdk.ModifierType.CONTROL_MASK) and keyval in (Gdk.KEY_s, Gdk.KEY_S):
                submit()
                return True
            return False

        ctrl.connect("key-pressed", on_key)
        entry.add_controller(ctrl)
        return entry

    def _info_entry(self, text: str, submit):
        # Notes are Markdown prose; use the auto-growing editor instead of a
        # single-line entry.  The widget also renders a preview below it.
        from .tag_note import TagNoteEditor

        return TagNoteEditor(
            text, submit, self.file_refs_for_text, lambda file_id: self._open_file(file_id)
        )

    def _tabs_referencing(self, kind: str, entity_id: int) -> int:
        count = 0
        for tab in self.tabs:
            if not (0 <= tab["hindex"] < len(tab["history"])):
                continue
            spec = tab["history"][tab["hindex"]]
            if spec.get("kind") == kind and int(spec.get("id", 0)) == entity_id:
                count += 1
        return count

    def _refresh_tab_titles(self) -> None:
        files: dict[int, str] = {}
        tags: dict[int, str] = {}
        with db.connect() as conn:
            for tab in self.tabs:
                if not (0 <= tab["hindex"] < len(tab["history"])):
                    continue
                spec = tab["history"][tab["hindex"]]
                kind = spec.get("kind")
                if kind == "file":
                    fid = int(spec["id"])
                    if fid not in files:
                        data = service.file_page(conn, fid)
                        files[fid] = (data["file"]["original_name"] if data else None) or f"文件 {fid}"
                    tab["title"] = files[fid]
                elif kind == "tag":
                    tid = int(spec["id"])
                    if tid not in tags:
                        tag = service.get_tag(conn, tid)
                        tags[tid] = tag["tag_name"] if tag else f"标签 {tid}"
                    tab["title"] = tags[tid]
        self._refresh_tabbar()

    def _reload_current(self) -> None:
        if not (0 <= self.current_tab < len(self.tabs)):
            return
        tab = self.tabs[self.current_tab]
        if not (0 <= tab["hindex"] < len(tab["history"])):
            return
        spec = tab["history"][tab["hindex"]]
        title, page, side = self._spec_page(spec)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        self._replace_current(title, key, page, record=False, side=side)

    def _refresh_tag_vector(self, tag_id: int) -> None:
        if not semantic.status(self.config)["available"]:
            return

        def work():
            try:
                with db.connect() as conn:
                    tag = service.get_tag(conn, tag_id)
                if tag is not None:
                    semantic.update_tag(self.config, tag)
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _refresh_file_vector(self, file_id: int) -> None:
        if not semantic.status(self.config)["available"]:
            return

        def work():
            try:
                with db.connect() as conn:
                    data = service.file_page(conn, file_id)
                if data is not None:
                    semantic.update_file(self.config, data["file"])
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _submit_file_rename(self, file_id: int, entry: Gtk.Entry) -> None:
        name = entry.get_text().strip()
        if not name:
            self._error("文件名不能为空")
            return
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
            if data is None:
                self._error("文件不存在")
                return
            old = data["file"]["original_name"] or data["file"]["rel_path"]
            if name == old:
                self.status.set_text("名称未改动")
                return
            impact = service.rename_impact(conn, "file", file_id)
        tabs = self._tabs_referencing("file", file_id)
        total = sum(impact.values()) + tabs
        detail = (
            f"文件挂接 {impact['file_tag']} · "
            f"文件关系 {impact['file_rel_out'] + impact['file_rel_in']}"
            f"（出 {impact['file_rel_out']} / 入 {impact['file_rel_in']}） · "
            f"打开的标签页 {tabs}"
        )

        def apply():
            try:
                with db.connect() as conn, conn.transaction():
                    actions.rename_file_record(conn, file_id, name)
            except Exception as exc:
                self._error(f"重命名失败：{exc}")
                return
            self.status.set_text(f"文件已重命名为「{name}」")
            self._refresh_tab_titles()
            self._reload_current()
            self._refresh_file_vector(file_id)

        if total == 0:
            apply()
            return
        self._confirm(
            "确认重命名文件",
            f"把「{old}」改为「{name}」，涉及 {total} 处改动：\n\n{detail}\n\n继续？",
            apply,
            yes="重命名",
        )

    def _submit_tag_rename(self, tag_id: int, entry: Gtk.Entry) -> None:
        name = entry.get_text().strip()
        if not name:
            self._error("标签名不能为空")
            return
        with db.connect() as conn:
            data = service.tag_page(conn, tag_id)
            if data is None:
                self._error("标签不存在")
                return
            old = data["tag"]["tag_name"]
            if name == old:
                self.status.set_text("名称未改动")
                return
            impact = service.rename_impact(conn, "tag", tag_id)
        tabs = self._tabs_referencing("tag", tag_id)
        total = sum(impact.values()) + tabs
        detail = (
            f"文件挂接 {impact['file_tag']} · "
            f"标签关系 {impact['tag_rel_out'] + impact['tag_rel_in'] + impact['tag_rel_rel']}"
            f"（出 {impact['tag_rel_out']} / 入 {impact['tag_rel_in']} / 作关系 {impact['tag_rel_rel']}） · "
            f"文件关系作关系 {impact['file_rel_rel']} · 打开的标签页 {tabs}"
        )

        def apply():
            try:
                with db.connect() as conn, conn.transaction():
                    actions.rename_tag(conn, tag_id, name)
            except Exception as exc:
                self._error(f"重命名失败：{exc}")
                return
            self.status.set_text(f"标签已重命名为「{name}」")
            self._refresh_tab_titles()
            self._reload_current()
            self._refresh_tag_vector(tag_id)

        if total == 0:
            apply()
            return
        self._confirm(
            "确认重命名标签",
            f"把「{old}」改为「{name}」，涉及 {total} 处改动：\n\n{detail}\n\n继续？",
            apply,
            yes="重命名",
        )

    def _submit_tag_info(self, tag_id: int, entry) -> None:
        info = entry.get_text().strip()
        try:
            with db.connect() as conn, conn.transaction():
                actions.update_tag_info(conn, tag_id, info or None)
        except Exception as exc:
            self._error(f"保存备注失败：{exc}")
            return
        self.status.set_text(
            "备注已保存，正在更新语义向量"
            if semantic.status(self.config)["available"]
            else "备注已保存"
        )
        self._refresh_tag_vector(tag_id)
        self._refresh_tab_titles()

    def file_id_for_path(self, path: Path | str) -> int | None:
        """Return the category.file id for a registered path, if any."""
        target = Path(path).expanduser().resolve(strict=False)
        try:
            with db.connect() as conn:
                for root, rel_path in self._registration_targets(target):
                    row = db.one(
                        conn,
                        "select file_id from category.file "
                        "where root_key = %s and rel_path = %s",
                        (str(root), rel_path),
                    )
                    if row is not None:
                        return int(row["file_id"])
        except Exception:
            return None
        return None

    def file_refs_for_text(
        self, text: str, *, exclude_file_id: int | None = None
    ) -> dict[int, tuple[str, str, int]]:
        """Resolve every ``{{file:N}}`` or ``{{category:N}}`` id in *text*."""
        ids = sorted(
            {
                int(m.group(1))
                for m in re.finditer(r"\{\{(?:file|category):(\d+)\}\}", text or "")
            }
        )
        if exclude_file_id is not None:
            ids = [file_id for file_id in ids if file_id != int(exclude_file_id)]
        return self._file_refs_for_ids(ids)

    def category_refs_for_text(
        self, text: str, *, exclude_file_id: int | None = None
    ) -> dict[int, tuple[str, str, int]]:
        """Resolve only ``{{category:N}}`` ids, for the Multae reference pool."""
        ids = sorted(
            {
                int(m.group(1))
                for m in re.finditer(r"\{\{category:(\d+)\}\}", text or "")
            }
        )
        if exclude_file_id is not None:
            ids = [file_id for file_id in ids if file_id != int(exclude_file_id)]
        return self._file_refs_for_ids(ids)

    def _file_refs_for_ids(
        self, ids: list[int]
    ) -> dict[int, tuple[str, str, int]]:
        if not ids:
            return {}
        refs: dict[int, tuple[str, str, int]] = {}
        try:
            with db.connect() as conn:
                rows = db.rows(
                    conn,
                    "select file_id, mime, root_key, rel_path, original_name "
                    "from category.file where file_id = any(%s)",
                    (ids,),
                )
        except Exception:
            return {}
        for row in rows:
            file_id = int(row["file_id"])
            path = Path(str(row["root_key"])) / str(row["rel_path"])
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            refs[file_id] = (
                str(row.get("original_name") or path.name),
                str(row.get("mime") or "application/octet-stream"),
                size,
            )
        return refs

    def _file_page(self, file_id: int) -> Gtk.Widget | tuple[Gtk.Widget, Callable[[], Gtk.Widget]]:
        with db.connect() as conn:
            data = service.file_page(conn, file_id)
        if data is None:
            return self._plain_page("文件不存在", [f"file_id = {file_id}"])
        f = data["file"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_entry = None

        def submit_name():
            if name_entry is not None:
                self._submit_file_rename(file_id, name_entry)

        name_entry = self._title_entry(f["original_name"] or "", submit_name)
        name_row.append(name_entry)
        hint = Gtk.Label(label="回车 / Ctrl+S 保存", xalign=0)
        hint.add_css_class("dim-label")
        name_row.append(hint)
        box.append(name_row)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        path = Path(f["root_key"]) / f["rel_path"]
        copy_id_btn = Gtk.Button(label="复制 ID")
        copy_id_btn.set_tooltip_text(
            f"复制 file_id {file_id}，可用于 {{{{category:{file_id}}}}}"
        )
        copy_id_btn.connect("clicked", lambda _b, fid=file_id: self._copy(str(fid)))
        top.append(copy_id_btn)
        open_btn = Gtk.Button(label="用外部程序打开")
        open_btn.set_halign(Gtk.Align.START)
        open_btn.connect("clicked", lambda _b, p=path, m=f["mime"]: self._open_external(p, m))
        top.append(open_btn)
        if path.suffix.lower() == ".multae" or (f["mime"] or "") == "application/x-multae":
            multae_btn = Gtk.Button(label="打开 .multae")
            multae_btn.add_css_class("suggested-action")
            multae_btn.set_tooltip_text("在内置多模态查看/编辑标签页中打开")
            multae_btn.connect("clicked", lambda _b, p=path: self._open_multae(p))
            top.append(multae_btn)
        if (f["mime"] or "").startswith("text/") or path.suffix.lower() in (".md", ".markdown"):
            edit_btn = Gtk.Button(label="编辑")
            edit_btn.set_tooltip_text("在内置 Markdown 编辑器中打开")
            edit_btn.connect("clicked", lambda _b, p=path: self._open_editor(p))
            top.append(edit_btn)
        box.append(top)
        meta = Gtk.Label(
            label=f"{f['rel_path']} · {f['mime'] or '未知类型'} · id {f['file_id']}",
            xalign=0,
        )
        meta.add_css_class("dim-label")
        meta.set_wrap(True)
        meta.set_tooltip_text("右键复制 ID 或路径")
        box.append(meta)
        # Anywhere on the content page should offer the id/path copy menu,
        # not only the two header rows.
        self._attach_file_page_menu(box, file_id, path)

        tags_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tags_head.append(self._section_label(f"标签（{len(data['tags'])}）"))
        add_tag_btn = Gtk.Button(icon_name="list-add-symbolic")
        add_tag_btn.add_css_class("flat")
        add_tag_btn.set_tooltip_text("添加标签")
        tags_head.append(add_tag_btn)
        box.append(tags_head)
        if data["tags"]:
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(12)
            for tag in data["tags"]:
                btn = Gtk.Button(label=tag["tag_name"])
                btn.add_css_class("pill")
                btn.connect("clicked", lambda _b, t=tag["tag_id"]: self._open_tag(t))
                flow.append(btn)
            box.append(flow)
        else:
            box.append(self._dim("没有标签"))

        add_tag_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        add_tag_area.set_visible(False)
        tag_field = self._candidate_entry("tag", "搜索要添加的标签…")
        tag_field.set_hexpand(True)
        tag_confirm = Gtk.Button(label="添加")
        tag_confirm.set_valign(Gtk.Align.START)
        tag_confirm.set_tooltip_text("添加")
        tag_confirm.add_css_class("suggested-action")
        tag_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tag_row.append(tag_field)
        tag_row.append(tag_confirm)
        add_tag_area.append(tag_row)
        box.append(add_tag_area)

        def toggle_tag_add(*_args):
            add_tag_area.set_visible(not add_tag_area.get_visible())
            if add_tag_area.get_visible():
                tag_field._entry.grab_focus()

        def add_tag(*_args):
            chosen = getattr(tag_field._entry, "_sel", None)
            if chosen is not None and any(int(tag["tag_id"]) == int(chosen[0]) for tag in data["tags"]):
                self.status.set_text("该标签已经在文件中")
                return
            try:
                tag_id = self._pick_tag(tag_field)
                tag_name = tag_field._entry.get_text().strip()
            except actions.ActionError as exc:
                self.status.set_text(str(exc))
                return

            def work(conn):
                actions.add_tag_to_file(conn, file_id, tag_id)

            if self._run(work, success=f"已添加标签：{tag_name}"):
                self._reload_file_view(file_id)
                self.status.set_text(f"已添加标签：{tag_name}")

        add_tag_btn.connect("clicked", toggle_tag_add)
        tag_confirm.connect("clicked", add_tag)
        tag_field._entry.connect("activate", add_tag)

        return box, lambda: self._file_side(data)

    def _tag_page(self, tag_id: int) -> Gtk.Widget | tuple[Gtk.Widget, Callable[[], Gtk.Widget]]:
        with db.connect() as conn:
            data = service.tag_page(conn, tag_id)
        if data is None:
            return self._plain_page("标签不存在", [f"tag_id = {tag_id}"])
        t = data["tag"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.set_margin_top(14)
        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_entry = None

        def submit_name():
            if name_entry is not None:
                self._submit_tag_rename(tag_id, name_entry)

        name_entry = self._title_entry(t["tag_name"], submit_name)
        name_row.append(name_entry)
        hint = Gtk.Label(label="回车 / Ctrl+S 保存", xalign=0)
        hint.add_css_class("dim-label")
        name_row.append(hint)
        box.append(name_row)
        info_entry = None

        def submit_info():
            if info_entry is not None:
                self._submit_tag_info(tag_id, info_entry)

        info_entry = self._info_entry(t["tag_info"] or "", submit_info)
        box.append(info_entry)

        files_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        files_head.append(self._section_label(f"文件（{len(data['files'])}）"))
        add_file_btn = Gtk.Button(icon_name="list-add-symbolic")
        add_file_btn.add_css_class("flat")
        add_file_btn.set_tooltip_text("添加文件")
        files_head.append(add_file_btn)
        box.append(files_head)
        if data["files"]:
            for f in data["files"]:
                btn = Gtk.Button(label=f["original_name"] or f["rel_path"])
                btn.add_css_class("flat")
                btn.set_halign(Gtk.Align.START)
                btn.connect("clicked", lambda _b, fid=f["file_id"]: self._open_file(fid))
                box.append(btn)
        else:
            box.append(self._dim("没有文件"))

        add_file_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        add_file_area.set_visible(False)
        file_field = self._candidate_entry("file", "搜索要添加的文件…")
        file_field.set_hexpand(True)
        file_confirm = Gtk.Button(label="添加")
        file_confirm.set_valign(Gtk.Align.START)
        file_confirm.set_tooltip_text("添加")
        file_confirm.add_css_class("suggested-action")
        file_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        file_row.append(file_field)
        file_row.append(file_confirm)
        add_file_area.append(file_row)
        box.append(add_file_area)

        def toggle_file_add(*_args):
            add_file_area.set_visible(not add_file_area.get_visible())
            if add_file_area.get_visible():
                file_field._entry.grab_focus()

        def add_file(*_args):
            try:
                file_id = self._pick_file(file_field)
                if any(int(f["file_id"]) == int(file_id) for f in data["files"]):
                    self.status.set_text("该文件已经在标签中")
                    return
                file_name = file_field._entry.get_text().strip()
            except actions.ActionError as exc:
                self.status.set_text(str(exc))
                return

            def work(conn):
                actions.add_tag_to_file(conn, file_id, tag_id)

            if self._run(work, success=f"已添加文件：{file_name}"):
                self._reload_tag_view(tag_id)
                self.status.set_text(f"已添加文件：{file_name}")

        add_file_btn.connect("clicked", toggle_file_add)
        file_confirm.connect("clicked", add_file)
        file_field._entry.connect("activate", add_file)

        return box, lambda: self._tag_side(data)

    def _file_side(self, data: dict[str, Any]) -> Gtk.Widget:
        f = data["file"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(10)
        self._append_edges(
            box, "出边", data["edges_out"], kind="file",
            self_id=int(f["file_id"]),
            self_name=f["original_name"] or f["rel_path"],
            outgoing=True,
        )
        self._append_edges(
            box, "入边", data["edges_in"], kind="file",
            self_id=int(f["file_id"]),
            self_name=f["original_name"] or f["rel_path"],
            outgoing=False,
        )
        return box

    def _tag_side(self, data: dict[str, Any]) -> Gtk.Widget:
        t = data["tag"]
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_top(8)
        box.set_margin_bottom(10)
        self._append_edges(
            box, "出边", data["edges_out"], kind="tag",
            self_id=int(t["tag_id"]), self_name=t["tag_name"], outgoing=True,
        )
        self._append_edges(
            box, "入边", data["edges_in"], kind="tag",
            self_id=int(t["tag_id"]), self_name=t["tag_name"], outgoing=False,
        )
        self._relation_type_section(
            box, "作为关系：标签 → 标签", data.get("rel_tag_edges", []), "tag",
            rel_name=t["tag_name"],
        )
        self._relation_type_section(
            box, "作为关系：文件 → 文件", data.get("rel_file_edges", []), "file",
            rel_name=t["tag_name"],
        )
        return box

    def _relation_type_section(
        self,
        box: Gtk.Box,
        title: str,
        edges: list[dict[str, Any]],
        kind: str,
        *,
        rel_name: str,
    ) -> None:
        box.append(self._section_label(f"{title}（{len(edges)}）"))
        if not edges:
            box.append(self._dim("没有"))
            return
        for edge in edges:
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.START)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            rel = Gtk.Label(label=f"{rel_name}: ")
            rel.add_css_class("self-ref")
            row.append(rel)
            row.append(Gtk.Label(label=edge["src_name"]))
            row.append(Gtk.Label(label="→"))
            dst_label = Gtk.Label(label=edge["dst_name"])
            dst_label.add_css_class("jump-target")
            row.append(dst_label)
            btn.set_child(row)
            btn.set_tooltip_text(f"{rel_name}: {edge['src_name']} → {edge['dst_name']}")
            dst = edge["dst_id"]
            if kind == "file":
                btn.connect("clicked", lambda _b, o=dst: self._open_file(o))
            else:
                btn.connect("clicked", lambda _b, o=dst: self._open_tag(o))
            box.append(btn)

    def _open_tag(self, tag_id: int) -> None:
        self._navigate_to({"kind": "tag", "id": tag_id}, new_tab=False)

    def _open_editor(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.tabs):
            if tab.get("editor_path") == target:
                self._switch_tab(index)
                return
        from .editor import CarpeEditor

        page = CarpeEditor(self, Path(target))
        self._new_tab(page.tab_title(), f"editor:{target}", page)
        if not self.tabs:
            return
        tab = self.tabs[-1]
        tab["editor_path"] = target
        tab["editor"] = page
        page.on_title_changed = lambda title, p=target: self._set_editor_tab_title(p, title)
        self._set_editor_tab_title(target, page.tab_title())

    def _set_editor_tab_title(self, path: str, title: str) -> None:
        for tab in self.tabs:
            if tab.get("editor_path") == path:
                tab["title"] = title
                self._refresh_tabbar()
                return

    def _open_multae(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.tabs):
            if tab.get("multae_path") == target:
                page = tab.get("multae")
                if page is not None:
                    try:
                        page.reload_if_changed(force=True)
                    except Exception as exc:
                        self._error(f"重新载入 .multae 失败：{exc}")
                self._switch_tab(index)
                return
        try:
            from .multae_view import MultaeView

            page = MultaeView(self, Path(target))
        except Exception as exc:
            self._error(f"打开 .multae 失败：{exc}")
            return
        self._new_tab(page.tab_title(), f"multae:{target}", page)
        if not self.tabs:
            return
        tab = self.tabs[-1]
        tab["multae_path"] = target
        tab["multae"] = page
        page.on_title_changed = lambda title, p=target: self._set_multae_tab_title(p, title)
        self._set_multae_tab_title(target, page.tab_title())

    def _set_multae_tab_title(self, path: str, title: str) -> None:
        for tab in self.tabs:
            if tab.get("multae_path") == path:
                tab["title"] = title
                self._refresh_tabbar()
                return

    def _request_close_multae(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.tabs):
            if tab.get("multae_path") == target:
                self._close_tab(index)
                return

    def _force_close_multae(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.tabs):
            if tab.get("multae_path") == target:
                self._close_tab_now(index)
                return

    def _request_close_editor(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.tabs):
            if tab.get("editor_path") == target:
                self._close_tab(index)
                return

    def _force_close_editor(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.tabs):
            if tab.get("editor_path") == target:
                self._close_tab_now(index)
                return

    def _open_file(self, file_id: int) -> None:
        self._navigate_to({"kind": "file", "id": file_id}, new_tab=False)

    def _open_file_new_tab(self, file_id: int) -> None:
        self._navigate_to({"kind": "file", "id": file_id}, new_tab=True)

    def _open_tag_new_tab(self, tag_id: int) -> None:
        self._navigate_to({"kind": "tag", "id": tag_id}, new_tab=True)

    def _show_search_tab(self, page: Gtk.Widget, title: str) -> None:
        for index, tab in enumerate(self.tabs):
            if tab.get("search"):
                old = tab["page"]
                name = self._unique_name()
                self.stack.add_named(page, name)
                if old.get_parent() is self.stack:
                    self.stack.remove(old)
                tab.update({"title": title, "page": page, "name": name, "key": "search", "side": None})
                self.current_tab = index
                self.stack.set_visible_child_name(name)
                self._refresh_tabbar()
                return
        before = len(self.tabs)
        self._new_tab(title, "search", page)
        if len(self.tabs) == before:
            self._replace_current(title, "search", page, side=None)
        for tab in self.tabs:
            tab["search"] = False
        self.tabs[self.current_tab]["search"] = True

    def _search_tab_current(self) -> bool:
        return 0 <= self.current_tab < len(self.tabs) and bool(self.tabs[self.current_tab].get("search"))

    def _append_edges(
        self,
        box: Gtk.Box,
        title: str,
        edges: list[dict[str, Any]],
        kind: str,
        *,
        self_id: int,
        self_name: str,
        outgoing: bool,
    ) -> None:
        box.append(self._section_label(f"{title}（{len(edges)}）"))
        if not edges:
            box.append(self._dim("没有"))
            return
        for edge in edges:
            other = edge["other_id"]
            if outgoing:
                src_name, dst_name = self_name, edge["other_name"]
                src_self, dst_self = True, other == self_id
            else:
                src_name, dst_name = edge["other_name"], self_name
                src_self, dst_self = other == self_id, True
            btn = Gtk.Button()
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.START)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            prefix = Gtk.Label(label=f"{edge['rel_name']}: ")
            row.append(prefix)
            src = Gtk.Label(label=src_name)
            dst = Gtk.Label(label=dst_name)
            if src_self:
                src.add_css_class("self-ref")
            if dst_self:
                dst.add_css_class("self-ref")
            if outgoing:
                dst.add_css_class("jump-target")
            else:
                src.add_css_class("jump-target")
            row.append(src)
            row.append(Gtk.Label(label="→"))
            row.append(dst)
            btn.set_child(row)
            btn.set_tooltip_text(f"{edge['rel_name']}: {src_name} → {dst_name}")
            if kind == "file":
                btn.connect("clicked", lambda _b, o=other: self._open_file(o))
            else:
                btn.connect("clicked", lambda _b, o=other: self._open_tag(o))
            box.append(btn)

    def _section_label(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("heading")
        label.set_margin_top(6)
        return label

    def _dim(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("dim-label")
        return label


    # -- 目录动作 -----------------------------------------------------
    def _run(self, fn, success: str | None = None) -> bool:
        try:
            with db.connect() as conn:
                with conn.transaction():
                    fn(conn)
        except Exception as exc:
            self._error(str(exc))
            return False
        if success:
            self.status.set_text(success)
        self._invalidate_search_cache()
        self.refresh()
        self._schedule_semantic_refresh()
        return True

    def _invalidate_search_cache(self) -> None:
        def walk(node: dict[str, Any]) -> None:
            node.pop("_results", None)
            for child in node.get("children", []):
                walk(child)

        for node in self.search_nodes:
            walk(node)
        for node in self.config.data.get("search_trees", []):
            walk(node)

    def _context_menu(self, row: Gtk.ListBoxRow) -> None:
        entry = getattr(row, "entry", None)
        if entry is None:
            return
        previous = getattr(self, "_context_popover", None)
        if previous is not None:
            try:
                previous.popdown()
            except Exception:
                pass
        pop = Gtk.Popover()
        pop.add_css_class("app-menu")
        pop.set_parent(row)
        # Keep a reference alive; otherwise the Python wrapper can be collected
        # while the popover is still mapped.
        self._context_popover = pop
        pop.connect("closed", self._on_context_menu_closed)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6); box.set_margin_bottom(6)
        box.set_margin_start(6); box.set_margin_end(6)
        items: list[tuple[str, Any]] = []
        if entry.get("kind") == "vdir":
            items += [
                ("查看该标签", lambda: self._open_tag(entry["tag_id"])),
                ("添加文件…", lambda: self._add_virtual_file(entry["root_id"], entry["tag_id"])),
                ("添加虚子目录…", lambda: self._add_virtual_child(entry["root_id"], entry["tag_id"])),
                ("移动到虚目录…", lambda: self._virtual_move_node(entry, False)),
                ("复制到虚目录…", lambda: self._virtual_move_node(entry, True)),
                ("重命名…", lambda: self._rename_virtual(entry["tag_id"], entry["name"])),
                ("删除标签…", lambda: self._delete_virtual_tag(entry)),
            ]
            if entry["tag_id"] == entry["root_id"]:
                items.append(("从列表移除", lambda: self._remove_virtual_root(entry["tag_id"])))
            else:
                items += [
                    ("注销（解除挂接）…", lambda: self._unhook_virtual(entry)),
                    ("抽出虚目录…", lambda: self._extract_virtual(entry)),
                    ("删除虚目录…", lambda: self._delete_virtual(entry)),
                ]
        elif entry.get("kind") == "vfile":
            items += [
                ("注销…", lambda: self._unregister(entry)),
                ("删除…", lambda: self._delete(entry)),
                ("从虚目录中移除", lambda: self._virtual_remove_file(entry)),
                ("移动到目录…", lambda: self._move(entry)),
                ("移动到虚目录…", lambda: self._virtual_transfer(entry, True)),
                ("复制到虚目录…", lambda: self._virtual_transfer(entry, False)),
                ("重命名…", lambda: self._rename(entry)),
                ("查看内容页", lambda: self._open_content_entry(entry, False)),
                ("用外部程序打开", lambda: self._open_entry_file(entry)),
                ("复制路径", lambda: self._copy(entry["path"])),
            ]
        elif entry["is_dir"]:
            items += [
                ("新建文件…", lambda: self._new_file(Path(entry["path"]))),
                ("新建目录…", lambda: self._new_dir(Path(entry["path"]))),
                ("重命名…", lambda: self._rename_dir(entry)),
                ("移动到目录…", lambda: self._move_dir(entry)),
                ("注销目录…", lambda: self._unregister_dir(entry)),
                ("删除目录…", lambda: self._delete_dir(entry)),
                ("复制路径", lambda: self._copy(entry["path"])),
            ]
            if entry["path"] in self.config.data.get("real_roots", []):
                items.append(("从列表移除", lambda: self._remove_root(entry["path"])))
        else:
            if entry["registered"]:
                items += [
                    ("注销…", lambda: self._unregister(entry)),
                    ("重命名…", lambda: self._rename(entry)),
                    ("移动到目录…", lambda: self._move(entry)),
                    ("添加到虚目录…", lambda: self._add_to_virtual(entry)),
                ]
            else:
                items += [("登记…", lambda: self._register(entry))]
            items += [
                ("查看内容页", lambda: self._open_content_entry(entry, False)),
                ("用外部程序打开", lambda: self._open_external(Path(entry["path"]), entry.get("mime"))),
                ("删除…", lambda: self._delete(entry)),
                ("复制路径", lambda: self._copy(entry["path"])),
            ]
        # Registered files (and virtual-file rows that carry a file_id) can be
        # referenced as {{category:<id>}}; make the id one click away.
        if entry.get("file_id") is not None and entry.get("kind") in ("file", "vfile"):
            file_id = int(entry["file_id"])
            items.append(("复制 ID", lambda: self._copy(str(file_id))))
        if not items:
            return
        for label, handler in items:
            btn = Gtk.Button(label=label)
            btn.add_css_class("flat")
            btn.set_halign(Gtk.Align.FILL)
            btn.connect("clicked", lambda _b, h=handler, p=pop: (p.popdown(), h()))
            box.append(btn)
        pop.set_child(box)
        pop.popup()

    def _on_context_menu_closed(self, pop: Gtk.Popover) -> None:
        if getattr(self, "_context_popover", None) is pop:
            self._context_popover = None

    def _attach_file_page_menu(self, widget: Gtk.Widget, file_id: int, path: Path) -> None:
        """Right-click menu on a content page header/meta row."""

        gesture = Gtk.GestureClick()
        gesture.set_button(3)
        # The page body is made of labels and a text entry; capture the
        # right-click before those children claim it for their own menus.
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def show_popover(_gesture, _n_press, x: float, y: float) -> None:
            if getattr(self, "_file_page_popover", None) is not None:
                return
            pop = Gtk.Popover()
            pop.add_css_class("app-menu")
            pop.set_parent(widget)
            self._file_page_popover = pop

            def closed(_pop) -> None:
                if getattr(self, "_file_page_popover", None) is pop:
                    self._file_page_popover = None

            pop.connect("closed", closed)
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            content.set_margin_top(6); content.set_margin_bottom(6)
            content.set_margin_start(6); content.set_margin_end(6)
            for label, handler in (
                ("复制 ID", lambda: self._copy(str(file_id))),
                ("复制路径", lambda: self._copy(str(path))),
            ):
                button = Gtk.Button(label=label)
                button.add_css_class("flat")
                button.set_halign(Gtk.Align.FILL)
                button.connect(
                    "clicked",
                    lambda _b, h=handler, p=pop: (p.popdown(), h()),
                )
                content.append(button)
            pop.set_child(content)
            rect = Gdk.Rectangle()
            rect.x = int(x)
            rect.y = int(y)
            rect.width = 1
            rect.height = 1
            pop.set_pointing_to(rect)
            pop.popup()

        gesture.connect("pressed", show_popover)
        widget.add_controller(gesture)

    def _copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.status.set_text(f"已复制：{text}")

    def _target_dir(self) -> Path:
        row = self.list.get_selected_row()
        entry = getattr(row, "entry", None) if row is not None else None
        if entry:
            path = Path(entry["path"])
            return path if entry["is_dir"] else path.parent
        return service.MANAGED_ROOT.resolve()

    def _new_file(self, directory: Path | None = None) -> None:
        base = directory or self._target_dir()
        self._form("新建文件", [("文件名", "")], lambda values: self._create_file(base, values["文件名"]))

    def _create_file(self, base: Path, name: str) -> None:
        name = name.strip()
        if not name:
            return
        path = base / name
        if path.exists():
            self._error(f"已存在：{path}")
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        except OSError as exc:
            self._error(f"创建失败：{exc}")
            return
        root = self._root_for(path)
        rel = path.relative_to(root)
        self._run(
            lambda conn: actions.create_file_record(
                conn, root_key=root, rel_path=rel, original_name=name
            ),
            success=f"已创建并登记：{name}",
        )

    def _new_dir(self, directory: Path | None = None) -> None:
        base = directory or self._target_dir()
        self._form("新建目录", [("目录名", "")], lambda values: self._create_dir(base, values["目录名"]))

    def _create_dir(self, base: Path, name: str) -> None:
        name = name.strip()
        if not name:
            return
        try:
            (base / name).mkdir(parents=False, exist_ok=True)
        except OSError as exc:
            self._error(f"创建失败：{exc}")
            return
        self.refresh()

    def _add_dir(self) -> None:
        self._form("添加目录", [("路径", "")], lambda values: self._do_add_dir(values["路径"]))

    def _new_managed_dir(self) -> None:
        self._form("新建目录", [("目录名", "")], lambda values: self._create_managed_dir(values["目录名"]))

    def _create_managed_dir(self, raw_name: str) -> None:
        name = raw_name.strip()
        if not name:
            return
        if name in {".", "..", "default", "file"} or "/" in name or "\\" in name:
            self._error("目录名不合法")
            return
        target = service.MANAGED_ROOT / name
        if target.exists():
            self._error(f"目录已存在：{target}")
            return
        try:
            target.mkdir()
        except OSError as exc:
            self._error(f"创建失败：{exc}")
            return
        self.section_open["real"] = True
        self.expanded.add(str(target.resolve()))
        self.refresh()
        self.status.set_text(f"已新建目录：{target}")

    def _existing_root_parent(self, path: Path) -> Path | None:
        roots = [Path(item).expanduser().resolve() for item in self.config.data.get("real_roots", [])]
        for root in roots:
            if path != root and root in path.parents:
                return root
        return None

    def _register_real_root(self, path: Path) -> None:
        if not self._run(lambda conn: actions.register_tree(conn, path), success=f"已扫描登记：{path}"):
            return
        self.config.add_real_root(path)
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
        self.expanded.add(str(path.resolve()))
        self.refresh()

    def _do_add_dir(self, raw: str) -> None:
        raw = raw.strip()
        if not raw:
            return
        path = Path(raw).expanduser()
        resolved = path.resolve()
        managed = service.MANAGED_ROOT.resolve()
        default = service.DEFAULT_DIR.resolve()
        if resolved == managed or resolved == default or managed in resolved.parents:
            self._error("不能添加受管目录 file 或 default 及其子目录")
            return
        roots = [Path(item).expanduser().resolve() for item in self.config.data.get("real_roots", [])]
        if resolved in roots:
            self._error("该目录已在实目录列表中")
            return
        if path.is_file():
            if managed in resolved.parents:
                self._error("该文件已在受管目录内，无需再添加")
                return
            self._confirm(
                "添加文件",
                f"这是文件路径，要复制到受管目录并登记吗？\n{path}",
                lambda: self._adopt_file(path),
            )
            return

        def after_nested() -> None:
            if not path.exists():
                self._confirm(
                    "创建目录",
                    f"目录不存在，要递归创建后添加吗？\n{path}",
                    lambda: self._create_and_add_dir(path),
                )
                return
            self._register_real_root(path)

        parent = self._existing_root_parent(resolved)
        if parent is not None:
            self._confirm(
                "添加子目录",
                f"该目录是已添加目录「{parent}」的子目录，仍要单独添加吗？\n{resolved}",
                after_nested,
                yes="仍然添加",
            )
            return
        after_nested()

    def _create_and_add_dir(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._error(f"创建失败：{exc}")
            return
        self._register_real_root(path)

    def _adopt_file(self, source: Path) -> None:
        service.ensure_managed_dirs()
        dest = service.DEFAULT_DIR / source.name
        if dest.exists():
            self._error(f"受管目录里已有同名文件：{dest}")
            return
        try:
            shutil.copy2(source, dest)
        except OSError as exc:
            self._error(f"复制失败：{exc}")
            return

        def work(conn):
            actions.create_file_record(
                conn,
                root_key=service.MANAGED_ROOT,
                rel_path=Path("default") / source.name,
                original_name=source.name,
            )

        self._run(work, success=f"已复制并登记：{dest}")

    def _register(self, entry: dict[str, Any]) -> None:
        default = entry["name"]
        self._form(
            "登记文件",
            [("文件名", default), ("标签（逗号分隔，可空）", "")],
            lambda values: self._do_register(entry, values),
        )

    def _do_register(self, entry: dict[str, Any], values: dict[str, str]) -> None:
        name = values["文件名"].strip() or entry["name"]
        tags = [x.strip() for x in values["标签（逗号分隔，可空）"].split(",") if x.strip()]
        root = self._root_for(entry["path"])
        rel = Path(entry["path"]).relative_to(root)

        for tag_name in tags:
            with db.connect() as conn:
                tag = actions.find_tag_by_name(conn, tag_name)
            if tag is not None:
                continue
            candidates = self._similar_tags(tag_name)
            if candidates and not self._confirm_similar(tag_name, candidates):
                return

        def work(conn):
            ids = []
            for tag_name in tags:
                tag = actions.find_tag_by_name(conn, tag_name)
                ids.append(int(tag["tag_id"]) if tag else actions.create_tag(conn, tag_name))
            actions.create_file_record(
                conn,
                root_key=root,
                rel_path=rel,
                original_name=name,
                mime=entry.get("mime") or actions.guess_mime(name),
                tag_ids=ids,
            )

        self._run(work, success=f"已登记：{name}")

    def _unregister(self, entry: dict[str, Any]) -> None:
        file_id = int(entry["file_id"])

        def apply():
            if self._run(
                lambda conn: actions.unregister_file(conn, file_id),
                success=f"已注销：{entry['name']}",
            ):
                self._forget_vectors(file_ids=[file_id])

        self._confirm(
            "注销文件",
            f"{entry['name']} 将从数据库中移除，磁盘文件保留。",
            apply,
        )

    def _delete(self, entry: dict[str, Any]) -> None:
        def really():
            file_id = int(entry.get("file_id") or 0)
            registered = bool(entry.get("registered"))

            def work(conn):
                if registered:
                    actions.unregister_file(conn, file_id)

            if not self._run(work):
                return
            if registered and file_id:
                self._forget_vectors(file_ids=[file_id])
            try:
                Path(entry["path"]).unlink()
            except OSError as exc:
                self._error(f"删除磁盘文件失败：{exc}")
                return
            self.refresh()

        self._confirm(
            "删除文件",
            f"{entry['name']} 会同时从数据库与磁盘删除，不能撤销。",
            really,
        )

    def _rename(self, entry: dict[str, Any]) -> None:
        self._form(
            "重命名",
            [("新文件名", entry["name"])],
            lambda values: self._do_rename(entry, values["新文件名"]),
        )

    def _do_rename(self, entry: dict[str, Any], new_name: str) -> None:
        new_name = new_name.strip()
        if not new_name or new_name == entry["name"]:
            return
        old = Path(entry["path"])
        new = old.with_name(new_name)
        if new.exists():
            self._error(f"已存在：{new}")
            return
        try:
            old.rename(new)
        except OSError as exc:
            self._error(f"重命名失败：{exc}")
            return
        root = self._root_for(new)
        rel = new.relative_to(root)

        def work(conn):
            actions.rename_file_record(conn, entry["file_id"], new_name)
            actions.update_file_path(conn, entry["file_id"], root_key=root, rel_path=rel)

        self._run(work, success=f"已重命名：{new_name}")

    def _move(self, entry: dict[str, Any]) -> None:
        self._form(
            "移动文件",
            [("目标目录（绝对路径）", str(Path(entry["path"]).parent)), ("新文件名（留空不改）", "")],
            lambda values: self._do_move(entry, values["目标目录（绝对路径）"], values["新文件名（留空不改）"]),
        )

    def _do_move(self, entry: dict[str, Any], raw_dir: str, raw_name: str) -> None:
        target_dir = Path(raw_dir).expanduser()
        if not target_dir.is_dir():
            self._error(f"目标目录不存在：{target_dir}")
            return
        name = raw_name.strip() or entry["name"]
        old = Path(entry["path"])
        new = target_dir.resolve() / name
        if new.exists():
            self._error(f"已存在：{new}")
            return
        if self._root_for_opt(new) is None:
            self._error("目标目录不在已配置的根目录下，请先把它添加为外部目录")
            return
        try:
            shutil.move(str(old), str(new))
        except OSError as exc:
            self._error(f"移动失败：{exc}")
            return
        root = self._root_for(new)
        rel = new.relative_to(root)

        def work(conn):
            if name != entry["name"]:
                actions.rename_file_record(conn, entry["file_id"], name)
            actions.update_file_path(conn, entry["file_id"], root_key=root, rel_path=rel)

        self._run(work, success=f"已移动：{new}")
        self._schedule_semantic_refresh()

    def _add_to_virtual(self, entry: dict[str, Any]) -> None:
        roots = [int(x) for x in self.config.data.get("virtual_roots", [])]
        if not roots:
            self._error("还没有虚根目录")
            return
        with db.connect() as conn:
            names = []
            for tag_id in roots:
                tag = service.get_tag(conn, tag_id)
                if tag:
                    names.append(tag["tag_name"])
        self._form(
            "添加到虚目录",
            [("虚目录 tag 名", names[0] if names else "")],
            lambda values: self._do_add_to_virtual(entry, values["虚目录 tag 名"]),
        )

    def _do_add_to_virtual(self, entry: dict[str, Any], raw: str) -> None:
        text = raw.strip()
        if not text:
            return
        with db.connect() as conn:
            tag = actions.find_tag_by_name(conn, text)
        if tag is None:
            self._error(f"找不到虚目录：{text}")
            return
        tag_id = int(tag["tag_id"])

        def work(conn):
            actions.add_tag_to_file(conn, entry["file_id"], tag_id)

        self._run(work, success=f"已添加到虚目录 {text}")
        self._schedule_semantic_refresh()

    def _open_entry_file(self, entry: dict[str, Any]) -> None:
        self._open_external(Path(entry["path"]), entry.get("mime"))

    def _open_external(self, path: Path, mime: str | None) -> None:
        if not self.config.openers_for(mime, path.suffix):
            self._choose_app_dialog(path, mime)
            return
        try:
            result = openers.open_path(path, mime, self.config)
        except openers.OpenError as exc:
            self._open_failed_dialog(path, exc)
            return
        self.status.set_text(f"已用 {result.label} 打开")

    def _choose_app_dialog(self, path: Path, mime: str | None) -> None:
        content_type = (mime or "").strip()
        if not content_type:
            try:
                content_type = Gio.content_type_guess(str(path), None)[0]
            except Exception:
                content_type = ""
        content_type = content_type or "application/octet-stream"
        win = Gtk.Window(transient_for=self, modal=True, title=f"打开方式：{path.name}")
        win.set_titlebar(Gtk.HeaderBar())
        win.set_default_size(520, 480)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        chooser = Gtk.AppChooserWidget.new(content_type)
        chooser.set_show_other(True)
        chooser.set_show_fallback(True)
        chooser.set_vexpand(True)
        chooser.set_hexpand(True)
        box.append(chooser)
        remember = Gtk.CheckButton(label=f"始终用所选应用打开 {content_type}")
        box.append(remember)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        open_btn = Gtk.Button(label="打开")
        open_btn.add_css_class("suggested-action")

        def choose(_b=None) -> None:
            info = chooser.get_app_info()
            if info is None:
                self._error("请先选择一个应用")
                return
            label = info.get_display_name() or info.get_name() or content_type
            try:
                info.launch(
                    [Gio.File.new_for_path(str(path))],
                    Gio.AppLaunchContext(),
                )
            except Exception as exc:
                self._error(f"打开失败：{exc}")
                return
            self.status.set_text(f"已用 {label} 打开")
            win.close()
            app_id = info.get_id()
            if remember.get_active() and app_id:
                self.config.add_opener(
                    content_type, None, label=label, app_id=app_id, front=True
                )
                try:
                    self.config.save()
                except Exception as exc:
                    self._error(f"配置保存失败：{exc}")

        open_btn.connect("clicked", choose)
        buttons.append(cancel); buttons.append(open_btn)
        box.append(buttons)
        win.set_child(box)
        win.present()

    def _open_failed_dialog(self, path: Path, exc: openers.OpenError) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="打开失败")
        win.set_titlebar(Gtk.HeaderBar())
        win.set_default_size(440, 220)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        message = Gtk.Label(label=f"无法使用登记的 opener 打开：{path.name}", xalign=0)
        message.set_wrap(True)
        box.append(message)
        detail = Gtk.Expander(label="错误详情")
        view = Gtk.TextView(editable=False, monospace=True)
        view.get_buffer().set_text(
            f"命令：{exc.command or '（无）'}\n错误：{exc}"
        )
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(view)
        scrolled.set_size_request(-1, 110)
        detail.set_child(scrolled)
        box.append(detail)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        choose = Gtk.Button(label="选择其他应用…")
        choose.add_css_class("suggested-action")
        fallback = Gtk.Button(label="用系统默认打开")
        cancel.connect("clicked", lambda _b: win.close())
        def use_system(_b):
            win.close()
            self._system_open(path)
        def choose_app(_b):
            win.close()
            self._choose_app_dialog(path, None)
        fallback.connect("clicked", use_system)
        choose.connect("clicked", choose_app)
        buttons.append(cancel); buttons.append(fallback); buttons.append(choose)
        box.append(buttons)
        win.set_child(box)
        win.present()

    def _system_open(self, path: Path) -> None:
        try:
            openers.system_open(path)
            self.status.set_text("已用系统默认程序打开")
        except openers.OpenError as exc:
            self._error(str(exc))


    # -- 对话框 -------------------------------------------------------
    def _form(self, title: str, fields: list[tuple[str, str]], on_ok) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title=title)
        win.set_default_size(380, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        entries: dict[str, Gtk.Entry] = {}
        for label, default in fields:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            cap = Gtk.Label(label=label, xalign=0)
            cap.add_css_class("caption")
            entry = Gtk.Entry()
            entry.set_text(default)
            row.append(cap)
            row.append(entry)
            box.append(row)
            entries[label] = entry
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        ok = Gtk.Button(label="确定")
        ok.add_css_class("suggested-action")
        def submit(_b=None):
            values = {k: e.get_text() for k, e in entries.items()}
            win.close()
            on_ok(values)
        ok.connect("clicked", submit)
        for entry in entries.values():
            entry.connect("activate", submit)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        win.set_child(box)
        win.present()
        if entries:
            next(iter(entries.values())).grab_focus()

    # -- 新建标签与关系 -----------------------------------------------
    def _entry_of(self, field) -> Gtk.Entry:
        return getattr(field, "_entry", field)

    def _select_candidate(self, field, ident: int, name: str) -> None:
        entry = self._entry_of(field)
        entry._suppress = True
        entry.set_text(name)
        entry._suppress = False
        entry._sel = (int(ident), name)
        if hasattr(field, "_sel"):
            field._sel = entry._sel
        scroller = getattr(field, "_scroller", None)
        if scroller is not None:
            scroller.set_visible(False)

    def _candidate_entry(self, kind: str, placeholder: str = "", on_pick=None):
        field = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        entry = Gtk.Entry()
        entry.set_placeholder_text(placeholder)
        entry.set_valign(Gtk.Align.CENTER)
        entry.set_vexpand(False)
        entry._sel = None
        entry._suppress = False
        field._entry = entry
        field._sel = None

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        listbox.add_css_class("candidate-list")
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.add_css_class("candidate-scroller")
        scroller.set_propagate_natural_height(True)
        scroller.set_max_content_height(160)
        scroller.set_min_content_height(0)
        scroller.set_visible(False)
        scroller.set_child(listbox)
        field._listbox = listbox
        field._scroller = scroller
        entry.set_hexpand(True)
        entry_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        entry_row.append(entry)
        semantic_star = self._semantic_star_toggle()
        sem_state = semantic.status(self.config)
        semantic_star.set_sensitive(bool(sem_state.get("available")))
        semantic_star.set_tooltip_text(
            "同时进行语义搜索" if sem_state.get("available")
            else f"语义搜索不可用：{sem_state.get('reason') or '未启用'}"
        )
        field._semantic_star = semantic_star
        entry_row.append(semantic_star)
        expand_btn = Gtk.Button(icon_name="view-grid-symbolic")
        expand_btn.add_css_class("flat")
        expand_btn.set_tooltip_text("展开候选列表")
        expand_btn.set_can_focus(False)
        entry_row.append(expand_btn)
        field._expand_btn = expand_btn
        field._entry_row = entry_row
        field.append(entry_row)
        field.append(scroller)

        state: dict[str, Any] = {"seq": 0, "items": {}}

        def select(ident: int, name: str) -> None:
            self._select_candidate(field, ident, name)
            if on_pick is not None:
                on_pick(int(ident), name)

        def add_item(item_kind: str, ident: int, name: str, badges: list[str], tip: str = "") -> None:
            key = (item_kind, int(ident))
            item = state["items"].get(key)
            if item is None:
                item = {"name": name, "badges": [], "tip": tip}
                state["items"][key] = item
            for badge in badges:
                if badge not in item["badges"]:
                    item["badges"].append(badge)
            if tip and not item.get("tip"):
                item["tip"] = tip

        def render() -> None:
            listbox.remove_all()
            expand_btn.set_sensitive(bool(state["items"]))
            if not state["items"]:
                scroller.set_visible(False)
                return
            for (_item_kind, ident), item in state["items"].items():
                row = Gtk.ListBoxRow()
                row._ident = ident
                row._name = item["name"]
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                label = Gtk.Label(label=item["name"], xalign=0)
                label.set_hexpand(True)
                label.set_ellipsize(Pango.EllipsizeMode.END)
                hbox.append(label)
                for badge in item["badges"]:
                    badge_label = Gtk.Label(label=badge)
                    badge_label.add_css_class("match-badge")
                    hbox.append(badge_label)
                if item.get("tip"):
                    hbox.set_tooltip_text(item["tip"])
                row.set_child(hbox)
                listbox.append(row)
            scroller.set_visible(True)

        def on_selected(_listbox, row) -> None:
            if row is not None:
                select(row._ident, row._name)

        listbox.connect("row-selected", on_selected)

        def open_expanded() -> None:
            win = Gtk.Window(transient_for=self, modal=True, title="选择文件" if kind == "file" else "选择标签")
            win.set_default_size(max(760, self.get_width() - 80), max(480, self.get_height() - 100))
            header = Gtk.HeaderBar()
            close = Gtk.Button(label="关闭")
            close.connect("clicked", lambda _b: win.close())
            header.pack_end(close)
            win.set_titlebar(header)
            scroller_big = Gtk.ScrolledWindow()
            scroller_big.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(2)
            flow.set_min_children_per_line(1)
            flow.set_column_spacing(8)
            flow.set_row_spacing(8)
            flow.set_valign(Gtk.Align.START)
            flow.set_margin_top(8)
            flow.set_margin_bottom(8)
            flow.set_margin_start(8)
            flow.set_margin_end(8)
            for (_item_kind, ident), item in state["items"].items():
                chip = Gtk.Button()
                chip.add_css_class("chip")
                chip.add_css_class("candidate-chip")
                chip.set_hexpand(False)
                chip.set_vexpand(False)
                chip.set_halign(Gtk.Align.START)
                chip.set_valign(Gtk.Align.START)
                hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                name_label = Gtk.Label(label=item["name"], xalign=0)
                name_label.set_hexpand(True)
                name_label.set_ellipsize(Pango.EllipsizeMode.END)
                name_label.set_max_width_chars(40)
                hbox.append(name_label)
                for badge in item["badges"]:
                    badge_label = Gtk.Label(label=badge)
                    badge_label.add_css_class("match-badge")
                    hbox.append(badge_label)
                chip.set_child(hbox)
                if item.get("tip"):
                    chip.set_tooltip_text(item["tip"])
                chip.connect("clicked", lambda _b, i=ident, n=item["name"]: (select(i, n), win.close()))
                flow.append(chip)
            if not flow.get_first_child():
                empty = Gtk.Label(label="没有候选，请先在输入框中输入内容", xalign=0)
                empty.add_css_class("dim-label")
                empty.set_margin_top(12)
                empty.set_margin_start(12)
                flow.append(empty)
            scroller_big.set_child(flow)
            win.set_child(scroller_big)
            field._expanded_window = win
            field._expanded_flow = flow
            win.present()

        expand_btn.connect("clicked", lambda _b: open_expanded())

        def apply_semantic(seq: int, hits: list[dict[str, Any]]) -> bool:
            if state["seq"] != seq or not semantic_star.get_active():
                return False
            tag_ids = {int(h["id"]) for h in hits if h["kind"] in ("tag_name", "tag_info") and kind == "tag"}
            file_ids = {int(h["id"]) for h in hits if h["kind"] == "file" and kind == "file"}
            tags: dict[int, Any] = {}
            files: dict[int, Any] = {}
            try:
                with db.connect() as conn:
                    if tag_ids:
                        for row in db.rows(
                            conn,
                            "select tag_id, tag_name, tag_info from category.tag where tag_id = any(%s)",
                            (list(tag_ids),),
                        ):
                            tags[int(row["tag_id"])] = row
                    if file_ids:
                        for row in db.rows(
                            conn,
                            "select file_id, coalesce(original_name, rel_path) as name, rel_path "
                            "from category.file where file_id = any(%s)",
                            (list(file_ids),),
                        ):
                            files[int(row["file_id"])] = row
            except Exception:
                return False
            for hit in hits:
                ident = int(hit["id"])
                pct = f"{float(hit['score']) * 100:.1f}%"
                if kind == "file" and hit["kind"] == "file":
                    row = files.get(ident)
                    name = row["name"] if row is not None else (hit.get("text") or f"file {ident}")
                    add_item("file", ident, name, [f"语义匹配 {pct}"])
                elif kind == "tag" and hit["kind"] in ("tag_name", "tag_info"):
                    row = tags.get(ident)
                    if row is None:
                        continue
                    prefix = "名称语义匹配 " if hit["kind"] == "tag_name" else "备注语义匹配 "
                    info = row.get("tag_info") or "（无备注）"
                    add_item(
                        "tag", ident, row["tag_name"], [prefix + pct],
                        f"名称：{row['tag_name']}\n备注：{info}",
                    )
            render()
            return False

        def semantic_fill(text: str, seq: int) -> None:
            if not self.config.data.get("semantic", {}).get("enabled"):
                return
            if not semantic.status(self.config).get("available"):
                return

            def worker() -> None:
                try:
                    hits = semantic.search(self.config, text, top_k=10)
                except Exception:
                    hits = []
                GLib.idle_add(apply_semantic, seq, hits)

            threading.Thread(target=worker, daemon=True).start()

        def basic_fill(text: str, seq: int) -> None:
            try:
                with db.connect() as conn:
                    result = service.basic_search(conn, text)
            except Exception:
                return
            if state["seq"] != seq:
                return
            state["items"] = {}
            needle = text.casefold()
            if kind == "file":
                for row in result["files"][:10]:
                    name = row["original_name"] or row["rel_path"]
                    add_item("file", int(row["file_id"]), name, ["匹配"])
            else:
                name_ids = {int(r["tag_id"]) for r in result["tags_name"]}
                info_ids = {int(r["tag_id"]) for r in result["tags_info"]}
                for row in result["tags"][:10]:
                    tag_id = int(row["tag_id"])
                    badges: list[str] = []
                    if tag_id in name_ids or needle in (row["tag_name"] or "").casefold():
                        badges.append("名称匹配")
                    if tag_id in info_ids or needle in (row.get("tag_info") or "").casefold():
                        badges.append("备注匹配")
                    if not badges:
                        badges.append("匹配")
                    info = row.get("tag_info") or "（无备注）"
                    add_item(
                        "tag", tag_id, row["tag_name"], badges,
                        f"名称：{row['tag_name']}\n备注：{info}",
                    )
            render()
            expand_btn.set_sensitive(bool(state["items"]))
            if semantic_star.get_active():
                semantic_fill(text, seq)

        def changed(_entry) -> None:
            if entry._suppress:
                return
            text = entry.get_text().strip()
            if entry._sel is not None and text != entry._sel[1]:
                entry._sel = None
                field._sel = None
            state["seq"] += 1
            seq = state["seq"]
            if not text:
                state["items"] = {}
                render()
                return

            def later() -> bool:
                if state["seq"] == seq:
                    basic_fill(text, seq)
                return False

            GLib.timeout_add(180, later)

        entry.connect("changed", changed)
        semantic_star.connect("toggled", lambda _b: changed(entry))
        return field

    def _pick_file(self, field) -> int:
        entry = self._entry_of(field)
        sel = getattr(entry, "_sel", None)
        if sel is None or entry.get_text().strip() != sel[1]:
            raise actions.ActionError("请先从候选中选择文件")
        return int(sel[0])

    def _pick_tag(self, field) -> int:
        entry = self._entry_of(field)
        sel = getattr(entry, "_sel", None)
        if sel is None or entry.get_text().strip() != sel[1]:
            raise actions.ActionError("请先从候选中选择标签")
        return int(sel[0])

    def _tag_or_prompt(self, field) -> int | None:
        try:
            return self._pick_tag(field)
        except actions.ActionError:
            entry = self._entry_of(field)
            name = entry.get_text().strip()
            if not name:
                self._error("请选择标签，或输入新标签名后新建")
                return None
            self._confirm(
                "新建标签",
                f"没有选中的标签「{name}」，要新建它吗？",
                yes="新建",
                on_yes=lambda: self._tag_create_dialog(
                    initial_name=name,
                    on_created=lambda tid, tname: self._select_candidate(field, tid, tname),
                ),
            )
            return None

    def _tag_create_dialog(self, *, initial_name: str = "", on_created=None) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="新建标签")
        win.set_default_size(420, 320)
        header = Gtk.HeaderBar()
        win.set_titlebar(header)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12); box.set_margin_bottom(12)
        box.set_margin_start(12); box.set_margin_end(12)
        name_entry = Gtk.Entry(placeholder_text="标签名", text=initial_name)
        info_entry = Gtk.Entry(placeholder_text="备注（可选）")
        box.append(Gtk.Label(label="标签名", xalign=0)); box.append(name_entry)
        box.append(Gtk.Label(label="备注", xalign=0)); box.append(info_entry)
        flags_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        checks = {}
        for key, label in (
            ("transitive", "可传递"),
            ("reflexive", "自反"),
            ("is_symmetric", "对称"),
        ):
            check = Gtk.CheckButton(label=label)
            checks[key] = check
            flags_box.append(check)
        box.append(Gtk.Label(label="作为关系时", xalign=0)); box.append(flags_box)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        create = Gtk.Button(label="新建")
        create.add_css_class("suggested-action")
        buttons.append(cancel); buttons.append(create)
        box.append(buttons)
        win.set_child(box)

        def commit() -> None:
            name = name_entry.get_text().strip()
            if not name:
                self._error("标签名不能为空")
                return
            flags = {key: check.get_active() for key, check in checks.items()}
            info = info_entry.get_text().strip() or None
            try:
                with db.connect() as conn, conn.transaction():
                    existing = actions.find_tag_by_name(conn, name)
                    if existing is not None:
                        tag_id = int(existing["tag_id"])
                    elif any(flags.values()):
                        tag_id = actions.create_relation_tag(conn, name, **flags, info=info)
                    else:
                        tag_id = actions.create_tag(conn, name, info)
            except Exception as exc:
                self._error(str(exc))
                return
            self._invalidate_search_cache()
            win.close()
            if on_created is not None:
                on_created(tag_id, name)

        cancel.connect("clicked", lambda _b: win.close())
        create.connect("clicked", lambda _b: commit())
        win.present()

    def _add_dialog(self, tab: str = "tag", mode: int = 0) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="添加")
        win.set_default_size(880, 520)
        header = Gtk.HeaderBar()
        win.set_titlebar(header)
        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        switcher = Gtk.StackSwitcher(stack=stack)
        header.set_title_widget(switcher)
        close_btn = Gtk.Button(label="关闭")
        header.pack_end(close_btn)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(12); outer.set_margin_bottom(12)
        outer.set_margin_start(14); outer.set_margin_end(14)

        # 标签页
        tag_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tag_name = Gtk.Entry(placeholder_text="标签名")
        tag_info = Gtk.Entry(placeholder_text="备注（可选）")
        tag_flags = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        tag_checks = {}
        for key, label in (
            ("transitive", "可传递"), ("reflexive", "自反"),
            ("is_symmetric", "对称"),
        ):
            check = Gtk.CheckButton(label=label)
            tag_checks[key] = check
            tag_flags.append(check)
        tag_btn = Gtk.Button(label="新建标签")
        tag_btn.add_css_class("suggested-action")
        tag_btn.set_halign(Gtk.Align.END)
        tag_page.append(Gtk.Label(label="标签名", xalign=0)); tag_page.append(tag_name)
        tag_page.append(Gtk.Label(label="备注", xalign=0)); tag_page.append(tag_info)
        tag_page.append(Gtk.Label(label="作为关系时", xalign=0)); tag_page.append(tag_flags)
        tag_page.append(tag_btn)
        stack.add_titled(tag_page, "tag", "标签")

        def create_tag_inline() -> None:
            name = tag_name.get_text().strip()
            if not name:
                self._error("标签名不能为空")
                return
            flags = {key: check.get_active() for key, check in tag_checks.items()}
            info = tag_info.get_text().strip() or None
            try:
                with db.connect() as conn, conn.transaction():
                    existing = actions.find_tag_by_name(conn, name)
                    if existing is not None:
                        tag_id = int(existing["tag_id"])
                    elif any(flags.values()):
                        tag_id = actions.create_relation_tag(conn, name, **flags, info=info)
                    else:
                        tag_id = actions.create_tag(conn, name, info)
            except Exception as exc:
                self._error(str(exc))
                return
            self._invalidate_search_cache()
            self.status.set_text(f"已新建标签「{name}」")
            win.close()

        tag_btn.connect("clicked", lambda _b: create_tag_inline())

        # 关系页
        rel_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        modes = Gtk.DropDown.new_from_strings([
            "文件 · 标签",
            "文件 → 文件 · 标签",
            "标签 → 标签 · 标签",
        ])
        forms = Gtk.Stack()
        forms.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        file_tag_page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        file_tag_page.set_valign(Gtk.Align.START)
        ft_file = self._candidate_entry("file", "文件")
        ft_tag = self._candidate_entry("tag", "标签")
        file_tag_page.append(ft_file)
        file_tag_page.append(Gtk.Label(label="·"))
        file_tag_page.append(ft_tag)
        forms.add_titled(file_tag_page, "file_tag", "文件 · 标签")

        ff_page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ff_page.set_valign(Gtk.Align.START)
        ff_tag = self._candidate_entry("tag", "关系标签")
        ff_src = self._candidate_entry("file", "文件 A")
        ff_dst = self._candidate_entry("file", "文件 B")
        for fld in (ff_tag, ff_src, ff_dst):
            fld.set_hexpand(True)
        for fld in (ff_src, ff_dst):
            fld._entry_row.add_css_class("triple-frame")
        ff_arrow = Gtk.Label(label="→")
        ff_arrow.add_css_class("title-2")
        ff_arrow.set_valign(Gtk.Align.CENTER)
        ff_page.append(ff_tag)
        ff_page.append(Gtk.Label(label=":"))
        ff_page.append(ff_src)
        ff_page.append(ff_arrow)
        ff_page.append(ff_dst)
        forms.add_titled(ff_page, "file_file_tag", "文件 → 文件 · 标签")

        tt_page = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tt_page.set_valign(Gtk.Align.START)
        tt_tag = self._candidate_entry("tag", "关系标签")
        tt_src = self._candidate_entry("tag", "标签 A")
        tt_dst = self._candidate_entry("tag", "标签 B")
        for fld in (tt_tag, tt_src, tt_dst):
            fld.set_hexpand(True)
        for fld in (tt_src, tt_dst):
            fld._entry_row.add_css_class("triple-frame")
        tt_arrow = Gtk.Label(label="→")
        tt_arrow.add_css_class("title-2")
        tt_arrow.set_valign(Gtk.Align.CENTER)
        tt_page.append(tt_tag)
        tt_page.append(Gtk.Label(label=":"))
        tt_page.append(tt_src)
        tt_page.append(tt_arrow)
        tt_page.append(tt_dst)
        forms.add_titled(tt_page, "tag_tag_tag", "标签 → 标签 · 标签")

        # 简化：直接监听 changed 更新箭头
        def arrow_updater(tag_entry: Gtk.Entry, arrow: Gtk.Label):
            def update(*_args) -> None:
                sel = getattr(tag_entry, "_sel", None)
                if not sel:
                    arrow.set_text("→")
                    return
                try:
                    with db.connect() as conn:
                        flags = actions.relation_flags(conn, int(sel[0]))
                except Exception:
                    flags = None
                arrow.set_text("↔" if (flags and flags.get("is_symmetric")) else "→")
            tag_entry._entry.connect("changed", update)
            return update

        arrow_updater(ff_tag, ff_arrow)
        arrow_updater(tt_tag, tt_arrow)

        rel_page.append(modes)
        rel_page.append(forms)
        rel_btn = Gtk.Button(label="添加关系")
        rel_btn.add_css_class("suggested-action")
        rel_btn.set_halign(Gtk.Align.END)
        rel_page.append(rel_btn)
        stack.add_titled(rel_page, "relation", "关系")
        outer.append(stack)
        win.set_child(outer)

        def switch_mode(*_args) -> None:
            forms.set_visible_child_name([
                "file_tag", "file_file_tag", "tag_tag_tag",
            ][modes.get_selected()])
        modes.connect("notify::selected", switch_mode)

        def add_relation() -> None:
            mode = modes.get_selected()
            try:
                if mode == 0:
                    file_id = self._pick_file(ft_file)
                    tag_id = self._tag_or_prompt(ft_tag)
                    if tag_id is None:
                        return
                elif mode == 1:
                    src = self._pick_file(ff_src)
                    dst = self._pick_file(ff_dst)
                    rel = self._tag_or_prompt(ff_tag)
                    if rel is None:
                        return
                else:
                    src = self._tag_or_prompt(tt_src)
                    if src is None:
                        return
                    dst = self._tag_or_prompt(tt_dst)
                    if dst is None:
                        return
                    rel = self._tag_or_prompt(tt_tag)
                    if rel is None:
                        return
            except actions.ActionError as exc:
                self._error(str(exc))
                return
            try:
                with db.connect() as conn, conn.transaction():
                    if mode == 0:
                        actions.add_tag_to_file(conn, file_id, tag_id)
                        text = "已添加文件-标签挂接"
                    elif mode == 1:
                        actions.ensure_relation(conn, rel)
                        actions.add_file_edge(conn, src, dst, rel)
                        text = "已添加文件-文件关系"
                    else:
                        actions.ensure_relation(conn, rel)
                        actions.add_tag_edge(conn, src, dst, rel)
                        text = "已添加标签-标签关系"
            except actions.ActionError as exc:
                self._error(str(exc))
                return
            except Exception as exc:
                self._error(str(exc))
                return
            self._invalidate_search_cache()
            self.status.set_text(text)
            win.close()

        rel_btn.connect("clicked", lambda _b: add_relation())
        close_btn.connect("clicked", lambda _b: win.close())
        def bind_arrow(tag_entry: Gtk.Entry, arrow: Gtk.Label) -> None:
            def update(*_args) -> None:
                sel = getattr(tag_entry, "_sel", None)
                if not sel:
                    arrow.set_text("→")
                    return
                try:
                    with db.connect() as conn:
                        flags = actions.relation_flags(conn, int(sel[0]))
                except Exception:
                    flags = None
                symmetric = bool(flags and flags.get("is_symmetric"))
                arrow.set_text("↔" if symmetric else "→")

            tag_entry._entry.connect("changed", update)

        bind_arrow(ff_tag, ff_arrow)
        bind_arrow(tt_tag, tt_arrow)

        switch_mode()
        if mode:
            modes.set_selected(mode)
            switch_mode()
        stack.set_visible_child_name(tab)
        win.present()
        self._add_widgets = {
            "win": win, "mode": modes, "stack": stack, "forms": forms,
            "ft_file": ft_file, "ft_tag": ft_tag,
            "ff_src": ff_src, "ff_dst": ff_dst, "ff_tag": ff_tag,
            "tt_src": tt_src, "tt_dst": tt_dst, "tt_tag": tt_tag,
            "ff_arrow": ff_arrow, "tt_arrow": tt_arrow,
            "add": rel_btn,
        }
        return win

    def _confirm(self, title: str, message: str, on_yes, yes: str = "删除") -> None:
        win = Gtk.Window(transient_for=self, modal=True, title=title)
        win.set_default_size(400, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        label = Gtk.Label(label=message, xalign=0, wrap=True)
        box.append(label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: win.close())
        ok = Gtk.Button(label=yes)
        ok.add_css_class("destructive-action")
        def submit(_b=None):
            win.close()
            on_yes()
        ok.connect("clicked", submit)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        win.set_child(box)
        win.present()

    def _error(self, message: str) -> None:
        win = Gtk.Window(transient_for=self, modal=True, title="出错了")
        win.set_default_size(420, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        label = Gtk.Label(label=message, xalign=0, wrap=True)
        label.set_selectable(True)
        box.append(label)
        close = Gtk.Button(label="关闭")
        close.set_halign(Gtk.Align.END)
        close.connect("clicked", lambda _b: win.close())
        box.append(close)
        win.set_child(box)
        win.present()

    # -- 设置 ---------------------------------------------------------
    def _settings(self) -> None:
        for index, tab in enumerate(self.tabs):
            if tab["key"] == "settings":
                self._switch_tab(index)
                return
        page = self._settings_page()
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(page)
        self._new_tab("设置", "settings", scroller)
        # Focusing the first spin button can make GtkScrolledWindow show a
        # scrolled position that hides the Cancel/Save row.
        GLib.idle_add(lambda: (scroller.get_vadjustment().set_value(0.0), False)[1])

    def _settings_page(self) -> Gtk.Widget:
        draft = copy.deepcopy(self.config)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(14); box.set_margin_bottom(14)
        box.set_margin_start(14); box.set_margin_end(14)
        box.set_hexpand(True)
        box.set_valign(Gtk.Align.START)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.append(Gtk.Label(label="语义搜索 top k", xalign=0))
        spin = Gtk.SpinButton.new_with_range(5, 30, 1)
        spin.set_value(draft.top_k)
        row.append(spin)
        box.append(row)

        srow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        srow.append(Gtk.Label(label="启用语义搜索", xalign=0))
        switch = Gtk.Switch()
        switch.set_active(bool(draft.semantic.get("enabled")))
        switch.set_halign(Gtk.Align.START)
        srow.append(switch)
        box.append(srow)

        drow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        download = Gtk.CheckButton(label="模型缺失时允许联网下载")
        download.set_active(bool(draft.semantic.get("allow_download")))
        download.set_tooltip_text(
            "关闭时只使用已缓存的 fastembed 模型，缺失会立即报错，不会卡在联网重试"
        )
        drow.append(download)
        box.append(drow)

        status_label = Gtk.Label(xalign=0)
        status_label.add_css_class("dim-label")
        status_label.set_wrap(True)
        box.append(status_label)

        def refresh_semantic_status(*_args):
            preview = dict(draft.semantic)
            preview["enabled"] = switch.get_active()
            preview["allow_download"] = download.get_active()
            st = semantic.status(preview)
            status_label.set_text(
                "语义搜索可用" if st["available"] else "语义搜索不可用：" + st["reason"]
            )

        switch.connect("notify::active", refresh_semantic_status)
        refresh_semantic_status()

        box.append(Gtk.Separator())

        editor_head = Gtk.Label(label="编辑器", xalign=0)
        editor_head.add_css_class("heading")
        box.append(editor_head)

        vrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        vrow.append(Gtk.Label(label="Vim 模式", xalign=0))
        vim_switch = Gtk.Switch()
        vim_switch.set_active(bool(draft.vim_mode))
        vim_switch.set_halign(Gtk.Align.START)
        vrow.append(vim_switch)
        box.append(vrow)

        recent_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        recent_row.append(Gtk.Label(label="最近输入高亮", xalign=0))
        recent_count = Gtk.SpinButton.new_with_range(0, 50, 1)
        recent_count.set_value(
            int(draft.data.get("multae", {}).get("recent_highlight_count", 5))
        )
        recent_count.set_tooltip_text("保留最近输入高亮的段数；0 表示关闭")
        recent_row.append(recent_count)
        recent_row.append(Gtk.Label(label="段", xalign=0))
        recent_mode = Gtk.DropDown.new_from_strings(["定时消失", "持续高亮"])
        recent_mode.set_selected(
            1
            if draft.data.get("multae", {}).get("recent_highlight_mode")
            == "persistent"
            else 0
        )
        recent_mode.set_tooltip_text("定时消失：约 1.2 秒后淡出；持续高亮：保留到超出段数")
        recent_row.append(recent_mode)
        box.append(recent_row)

        hist_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hist_row.append(Gtk.Label(label="保留最近版本", xalign=0))
        hist_versions = Gtk.SpinButton.new_with_range(3, 100, 1)
        hist_versions.set_value(draft.history_max_versions)
        hist_row.append(hist_versions)
        hist_row.append(Gtk.Label(label="个；保留天数", xalign=0))
        hist_days = Gtk.SpinButton.new_with_range(2, 365, 1)
        hist_days.set_value(draft.history_max_days)
        hist_row.append(hist_days)
        box.append(hist_row)
        hist_hint = Gtk.Label(
            label="两个条件同时满足才保留；最新一份始终保留。仅在文件保存前记录旧版本。",
            xalign=0,
        )
        hist_hint.add_css_class("dim-label")
        hist_hint.set_wrap(True)
        box.append(hist_hint)

        multae_hist_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        multae_hist_row.append(Gtk.Label(label=".multae 历史快照", xalign=0))
        multae_versions = Gtk.SpinButton.new_with_range(1, 20, 1)
        multae_versions.set_value(draft.multae_history_versions)
        multae_versions.set_tooltip_text("每次保存前保留的旧 .multae 版本数")
        multae_hist_row.append(multae_versions)
        multae_hist_row.append(Gtk.Label(label="个；保留天数", xalign=0))
        multae_days = Gtk.SpinButton.new_with_range(1, 90, 1)
        multae_days.set_value(draft.multae_history_days)
        multae_hist_row.append(multae_days)
        box.append(multae_hist_row)
        multae_hist_hint = Gtk.Label(
            label="保存前用硬链接保留旧文件；在 Multae 工具栏「历史」里恢复。",
            xalign=0,
        )
        multae_hist_hint.add_css_class("dim-label")
        multae_hist_hint.set_wrap(True)
        box.append(multae_hist_hint)

        def clear_history(_button=None):
            self._confirm(
                "清空历史",
                "确定删除所有文件的历史快照和未保存草稿？此操作不可撤销。",
                self._clear_all_history,
                yes="清空",
            )

        hist_clear = Gtk.Button(label="清空全部历史…")
        hist_clear.set_halign(Gtk.Align.START)
        hist_clear.connect("clicked", clear_history)
        box.append(hist_clear)

        box.append(Gtk.Separator())
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        actions.set_halign(Gtk.Align.END)
        box.append(actions)

        quick_head = Gtk.Label(
            label="快捷打开（单击文件直接进入；未配置的格式仍打开内容页）", xalign=0
        )
        quick_head.add_css_class("heading")
        box.append(quick_head)
        quick_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.append(quick_list)
        quick_add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        quick_ext = Gtk.Entry(placeholder_text="扩展名或 MIME，如 md")
        quick_ext.set_hexpand(True)
        quick_target = Gtk.DropDown.new_from_strings(["Carpe", "Multae", "外部程序"])
        quick_add_row.append(quick_ext)
        quick_add_row.append(quick_target)
        quick_add = Gtk.Button(label="+ 添加快捷打开")
        quick_add.add_css_class("flat")
        quick_add_row.append(quick_add)
        box.append(quick_add_row)

        def rebuild_quick() -> None:
            child = quick_list.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                quick_list.remove(child)
                child = nxt
            entries = draft.data.get("quick_openers", [])
            if not entries:
                quick_list.append(self._dim("没有快捷打开项"))
                return
            for index, item in enumerate(entries):
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                target_label = {
                    "carpe": "Carpe",
                    "multae": "Multae",
                    "external": "外部程序",
                }.get(item.get("builtin"), "Carpe")
                label = Gtk.Label(
                    label=f"{item.get('mime', '')} → {target_label}",
                    xalign=0,
                )
                label.set_hexpand(True)
                row.append(label)
                remove = Gtk.Button(label="×")
                remove.add_css_class("flat")
                remove.set_tooltip_text("移除")
                remove.connect(
                    "clicked",
                    lambda _b, i=index: (draft.data["quick_openers"].pop(i), rebuild_quick()),
                )
                row.append(remove)
                quick_list.append(row)

        def add_quick(_b=None) -> None:
            raw = quick_ext.get_text().strip()
            if not raw:
                return
            try:
                key = cfg.normalize_opener_key(raw)
            except ValueError as exc:
                self._error(str(exc))
                return
            entries = draft.data.setdefault("quick_openers", [])
            if any(item.get("mime") == key for item in entries):
                self._error(f"已存在快捷打开项：{key}")
                return
            builtin = ("carpe", "multae", "external")[
                max(0, min(2, quick_target.get_selected()))
            ]
            entries.append({"mime": key, "builtin": builtin})
            quick_ext.set_text("")
            rebuild_quick()

        quick_add.connect("clicked", add_quick)
        quick_ext.connect("activate", lambda _e: add_quick())
        rebuild_quick()

        box.append(Gtk.Separator())

        head = Gtk.Label(
            label="opener（按 MIME 分组；展开后拖动 opener 调整优先级）", xalign=0
        )
        head.add_css_class("heading")
        box.append(head)

        add_mime = Gtk.Button(label="＋ 添加 MIME")
        add_mime.add_css_class("flat")
        add_mime.set_halign(Gtk.Align.START)
        add_mime.set_tooltip_text("先添加一个 MIME/扩展名，才能在其下添加 opener")
        add_mime.connect("clicked", lambda _b: open_editor(None))
        box.append(add_mime)

        listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.append(listing)

        expanded: dict[str, bool] = {
            key: True for key in draft.opener_keys()
        }

        def target_text(item: dict[str, Any]) -> str:
            return (
                item.get("label")
                or item.get("command")
                or item.get("app_id")
                or "系统默认"
            )

        def attach_drag(row: Gtk.Box, index: int, key: str) -> None:
            source = Gtk.DragSource.new()
            source.set_actions(Gdk.DragAction.MOVE)

            def prepare(_source, _x, _y):
                value = GObject.Value()
                value.init(GObject.TYPE_INT)
                value.set_int(index)
                return Gdk.ContentProvider.new_for_value(value)

            def begin(src, _drag):
                src.set_icon(Gtk.WidgetPaintable.new(row), 8, 8)

            source.connect("prepare", prepare)
            source.connect("drag-begin", begin)
            row.add_controller(source)

            target = Gtk.DropTarget.new(GObject.TYPE_INT, Gdk.DragAction.MOVE)

            def drop(_target, value, _x, y):
                try:
                    drag_index = int(value)
                except (TypeError, ValueError):
                    return False
                items = draft.data["openers"]
                if not (0 <= drag_index < len(items)) or not (0 <= index < len(items)):
                    return False
                if items[drag_index]["mime"] != key:
                    return False
                if drag_index == index:
                    return False
                after = y > max(1, row.get_height()) / 2
                if not self._reorder_opener_drop(
                    draft, key, drag_index, index, after
                ):
                    return False
                expanded[key] = True
                rebuild()
                return True

            target.connect("drop", drop)
            row.add_controller(target)

        def rebuild() -> None:
            child = listing.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                listing.remove(child)
                child = nxt
            for key in draft.opener_keys():
                rows = draft.openers_in_group(key)
                group = Gtk.Expander(label=f"{key}（{len(rows)}）")
                group.set_expanded(expanded.get(key, True))
                group.connect(
                    "notify::expanded",
                    lambda ex, _param, k=key: expanded.__setitem__(k, ex.get_expanded()),
                )
                body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
                body.set_margin_start(10)
                body.set_margin_top(2)
                for rank, (index, item) in enumerate(rows, 1):
                    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                    row.add_css_class("opener-row")
                    rank_label = Gtk.Label(label=f"#{rank}")
                    rank_label.add_css_class("dim-label")
                    rank_label.set_size_request(24, -1)
                    row.append(rank_label)
                    handle = Gtk.Label(label="⠿")
                    handle.add_css_class("dim-label")
                    handle.set_tooltip_text("拖动调整该 MIME 内的优先级")
                    row.append(handle)
                    label = Gtk.Label(label=target_text(item), xalign=0)
                    label.set_hexpand(True)
                    label.set_ellipsize(Pango.EllipsizeMode.END)
                    row.append(label)
                    edit = Gtk.Button(label="编辑")
                    edit.add_css_class("flat")
                    edit.connect(
                        "clicked", lambda _b, i=index, k=key: open_editor(k, i)
                    )
                    remove = Gtk.Button(label="×")
                    remove.add_css_class("flat")
                    remove.set_tooltip_text("移除")
                    remove.connect(
                        "clicked",
                        lambda _b, i=index: (
                            draft.remove_opener_at(i) and rebuild()
                        ),
                    )
                    row.append(edit)
                    row.append(remove)
                    attach_drag(row, index, key)
                    body.append(row)
                plus = Gtk.Button(label="+")
                plus.add_css_class("flat")
                plus.add_css_class("opener-add")
                plus.set_hexpand(True)
                plus.set_size_request(-1, 24)
                plus.set_tooltip_text(f"为 {key} 添加 opener")
                plus.connect("clicked", lambda _b, k=key: open_editor(k))
                body.append(plus)
                group.set_child(body)
                listing.append(group)

        form_hint = Gtk.Label(
            label="先添加 MIME，再点分组末的 + 添加 opener；拖动行调整同一 MIME 内的优先级，× 移除。命令留空表示交给系统默认程序，可执行文件必须存在。",
            xalign=0,
        )
        form_hint.add_css_class("dim-label")
        form_hint.set_wrap(True)

        def open_editor(key: str | None, index: int | None = None) -> None:
            adding_key = key is None
            title = (
                "添加 MIME"
                if adding_key
                else ("编辑 opener" if index is not None else f"为 {key} 添加 opener")
            )
            win = Gtk.Window(transient_for=self, modal=True, title=title)
            win.set_default_size(460, -1)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_margin_top(12); box.set_margin_bottom(12)
            box.set_margin_start(12); box.set_margin_end(12)
            key_entry = None
            cmd_entry = None
            old: dict[str, Any] | None = None
            if adding_key:
                box.append(Gtk.Label(label="MIME 或扩展名", xalign=0))
                key_entry = Gtk.Entry(placeholder_text="如 text/markdown / md")
                box.append(key_entry)
            else:
                box.append(Gtk.Label(label=f"MIME/扩展名：{key}", xalign=0))
                cmd_entry = Gtk.Entry()
                if index is not None:
                    old = draft.data["openers"][index]
                    cmd_entry.set_text(old.get("command") or "")
                    if old.get("app_id"):
                        cmd_entry.set_placeholder_text(
                            f"应用：{old.get('label') or old.get('app_id')}（留空保留）"
                        )
                cmd_entry.set_placeholder_text(
                    cmd_entry.get_placeholder_text()
                    or "命令，如 evince %f（可留空）"
                )
                box.append(cmd_entry)
            status = Gtk.Label(xalign=0)
            status.add_css_class("error")
            status.set_wrap(True)
            box.append(status)
            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            buttons.set_halign(Gtk.Align.END)
            cancel = Gtk.Button(label="取消")
            cancel.connect("clicked", lambda _b: win.close())
            save = Gtk.Button(label="确定")
            save.add_css_class("suggested-action")

            def submit(_b=None) -> None:
                try:
                    if adding_key:
                        assert key_entry is not None
                        new_key = cfg.normalize_opener_key(key_entry.get_text())
                        if new_key in draft.opener_keys():
                            raise ValueError("该 MIME/扩展名已存在")
                        draft.add_opener_group(new_key)
                        expanded[new_key] = True
                    else:
                        assert cmd_entry is not None
                        command = cfg.validate_opener_command(cmd_entry.get_text())
                        if index is None:
                            draft.add_opener(key, command)
                        else:
                            assert old is not None
                            keep_app = old.get("app_id") if command is None else None
                            draft.update_opener(
                                index,
                                key,
                                command,
                                label=old.get("label") if keep_app else None,
                                app_id=keep_app,
                            )
                except ValueError as exc:
                    status.set_text(str(exc))
                    return
                win.close()
                rebuild()

            save.connect("clicked", submit)
            for entry in (key_entry, cmd_entry):
                if entry is not None:
                    entry.connect("activate", submit)
            buttons.append(cancel)
            buttons.append(save)
            box.append(buttons)
            win.set_child(box)
            win.present()
            if key_entry is not None:
                key_entry.grab_focus()
            elif cmd_entry is not None:
                cmd_entry.grab_focus()

        box.append(form_hint)
        rebuild()

        shortcut_box, shortcut_entries = self._build_shortcut_settings(draft)

        cancel = Gtk.Button(label="取消")
        cancel.connect("clicked", lambda _b: self._close_settings_tab())
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        def do_save(_b=None):
            seen_shortcuts: dict[str, str] = {}
            for action, entry in shortcut_entries.items():
                normalized = self._normalize_shortcut_input(entry.get_text())
                if normalized is None:
                    self._error(
                        f"快捷键无效：{entry.get_text().strip()}；"
                        "示例：Ctrl+E、Ctrl+Shift+R 或 <Control>e"
                    )
                    return
                if normalized and normalized in seen_shortcuts:
                    self._error(
                        f"快捷键重复：{normalized} 同时用于"
                        f"{cfg.SHORTCUT_LABELS[seen_shortcuts[normalized]]}和"
                        f"{cfg.SHORTCUT_LABELS[action]}"
                    )
                    return
                if normalized:
                    seen_shortcuts[normalized] = action
                draft.data.setdefault("shortcuts", {})[action] = normalized
            try:
                draft._validate()
                for item in draft.data["openers"]:
                    cfg.normalize_opener_key(item["mime"])
                    cfg.validate_opener_command(item.get("command"))
            except ValueError as exc:
                self._error(f"opener 无效：{exc}")
                return
            draft.top_k = int(spin.get_value())
            draft.semantic["enabled"] = switch.get_active()
            draft.semantic["allow_download"] = download.get_active()
            draft.vim_mode = vim_switch.get_active()
            multae_cfg = draft.data.setdefault("multae", {})
            multae_cfg["recent_highlight_count"] = int(recent_count.get_value())
            multae_cfg["recent_highlight_mode"] = (
                "persistent" if recent_mode.get_selected() == 1 else "timed"
            )
            for tab in self.tabs:
                view = tab.get("multae")
                if view is not None:
                    view.apply_recent_settings()
            draft.history_max_versions = int(hist_versions.get_value())
            draft.history_max_days = int(hist_days.get_value())
            draft.multae_history_versions = int(multae_versions.get_value())
            draft.multae_history_days = int(multae_days.get_value())
            try:
                draft.save()
            except Exception as exc:
                self._error(f"保存失败：{exc}")
                return
            self.config.data = draft.data
            self.config._validate()
            self._semantic_backoff_until = 0.0
            self._semantic_last_error = ""
            self._refresh_semantic_state()
            removed = 0
            try:
                removed = self.history.prune_all(
                    max_versions=draft.history_max_versions,
                    max_days=draft.history_max_days,
                )
                removed += self.history.prune_multae_all(
                    max_versions=draft.multae_history_versions,
                    max_days=draft.multae_history_days,
                )
            except Exception as exc:
                self.status.set_text(f"设置已保存，但历史清理失败：{exc}")
            else:
                self.status.set_text(
                    "设置已保存" + (f"，已清理 {removed} 个历史版本" if removed else "")
                )
            self._close_settings_tab()
            if switch.get_active():
                self._semantic_backfill(force=True)
        save.connect("clicked", do_save)
        actions.append(cancel)
        actions.append(save)
        box.remove(actions)

        # The settings used to be one long flat column.  Split it at the
        # separators we already emit, then put each group in an expander so
        # semantic search, editor/history and file/openers can be folded
        # independently.
        children: list[Gtk.Widget] = []
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            children.append(child)
            child = nxt
        segments: list[list[Gtk.Widget]] = [[]]
        for child in children:
            if isinstance(child, Gtk.Separator):
                segments.append([])
            else:
                segments[-1].append(child)

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.set_margin_top(14); page.set_margin_bottom(14)
        page.set_margin_start(14); page.set_margin_end(14)
        page.set_hexpand(True)
        page.set_valign(Gtk.Align.START)
        page.append(actions)
        titles = ["语义搜索", "编辑器与历史", "文件快捷打开", "打开方式（opener）"]
        for index, segment in enumerate(segments):
            title = titles[index] if index < len(titles) else "其他设置"
            expander = Gtk.Expander(label=title)
            expander.set_expanded(True)
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            content.set_margin_top(6)
            for widget in segment:
                box.remove(widget)
                if isinstance(widget, Gtk.Label) and widget.has_css_class("heading"):
                    continue
                content.append(widget)
            expander.set_child(content)
            page.append(expander)
        shortcut_expander = Gtk.Expander(label="快捷键")
        shortcut_expander.set_expanded(True)
        shortcut_expander.set_child(shortcut_box)
        page.append(shortcut_expander)
        return page

    def _build_shortcut_settings(
        self, draft: cfg.Config
    ) -> tuple[Gtk.Widget, dict[str, Gtk.Entry]]:
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hint = Gtk.Label(
            label=(
                "输入 GTK 快捷键，例如 Ctrl+E、Ctrl+Shift+R 或 <Control>e；"
                "留空表示禁用。保存后立即生效。"
            ),
            xalign=0,
        )
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        body.append(hint)
        entries: dict[str, Gtk.Entry] = {}
        for action, label in cfg.SHORTCUT_LABELS.items():
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = Gtk.Label(label=label, xalign=0)
            name.set_size_request(140, -1)
            row.append(name)
            entry = Gtk.Entry()
            entry.set_hexpand(True)
            entry.set_width_chars(18)
            entry.set_text(
                str(draft.data.get("shortcuts", {}).get(action, ""))
            )
            entry.set_placeholder_text(cfg.SHORTCUT_DEFAULTS[action])
            row.append(entry)
            entries[action] = entry
            reset = Gtk.Button(label="默认")
            reset.add_css_class("flat")
            reset.set_tooltip_text(f"恢复 {cfg.SHORTCUT_DEFAULTS[action]}")
            reset.connect(
                "clicked",
                lambda _b, e=entry, a=action: e.set_text(cfg.SHORTCUT_DEFAULTS[a]),
            )
            row.append(reset)
            body.append(row)
        return body, entries

    def _normalize_shortcut_input(self, raw: str) -> str | None:
        """Accept friendly ``Ctrl+E`` as well as GTK ``<Control>e`` syntax."""
        text = (raw or "").strip()
        if not text:
            return ""
        valid, key, mods = Gtk.accelerator_parse(text)
        if valid and key:
            if not mods and not (Gdk.keyval_name(key) or "").startswith("F"):
                return None
            return Gtk.accelerator_name(key, Gdk.ModifierType(mods))
        parts = [part.strip() for part in text.split("+") if part.strip()]
        if not parts:
            return None
        key_token = parts[-1]
        mods = 0
        for part in parts[:-1]:
            lowered = part.lower()
            if lowered in ("ctrl", "control"):
                mods |= Gdk.ModifierType.CONTROL_MASK
            elif lowered == "shift":
                mods |= Gdk.ModifierType.SHIFT_MASK
            elif lowered in ("alt", "mod1"):
                mods |= Gdk.ModifierType.ALT_MASK
            elif lowered in ("super", "meta", "win"):
                mods |= Gdk.ModifierType.SUPER_MASK
            else:
                return None
        if len(key_token) == 1:
            key_token = key_token.lower()
        elif key_token.lower() in ("esc", "escape"):
            key_token = "Escape"
        elif key_token.lower() in ("enter", "return"):
            key_token = "Return"
        elif key_token.lower() in ("space", "spacebar"):
            key_token = "space"
        if mods == 0 and len(key_token) == 1:
            # A bare letter would swallow normal typing in every text field.
            return None
        valid, key, parsed_mods = Gtk.accelerator_parse(key_token)
        if not valid or not key or parsed_mods != 0:
            return None
        if not mods and not key_token.upper().startswith("F"):
            return None
        return Gtk.accelerator_name(key, Gdk.ModifierType(mods))

    def _clear_all_history(self) -> None:
        try:
            self.history.clear()
        except Exception as exc:
            self._error(f"清空历史失败：{exc}")
            return
        self.status.set_text("历史已清空")

    def _close_settings_tab(self) -> None:
        for index, tab in enumerate(self.tabs):
            if tab["key"] == "settings":
                self._close_tab(index)
                return

    def _reorder_opener_drop(
        self,
        config_obj: cfg.Config,
        key: str,
        drag_index: int,
        target_index: int,
        after: bool,
    ) -> bool:
        items = config_obj.data["openers"]
        if not (0 <= drag_index < len(items)) or not (0 <= target_index < len(items)):
            return False
        if items[drag_index]["mime"] != key or items[target_index]["mime"] != key:
            return False
        if drag_index == target_index:
            return False
        ordered = [
            index
            for index, item in enumerate(items)
            if item["mime"] == key and index != drag_index
        ]
        insert = ordered.index(target_index) + (1 if after else 0)
        ordered.insert(insert, drag_index)
        return config_obj.reorder_opener_group(key, ordered)

    def _move_dir(self, entry: dict[str, Any]) -> None:
        self._form(
            "移动目录",
            [("目标目录（绝对路径）", str(Path(entry["path"]).parent))],
            lambda values: self._do_move_dir(entry, values["目标目录（绝对路径）"]),
        )

    def _do_move_dir(self, entry: dict[str, Any], raw: str) -> None:
        old = Path(entry["path"]).resolve()
        if old == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能移动")
            return
        target = Path(raw).expanduser().resolve()
        if not target.is_dir():
            self._error(f"目标目录不存在：{target}")
            return
        if target == old or old in target.parents:
            self._error("不能移动到自身或自己的子目录")
            return
        new = target / old.name
        if new.exists():
            self._error(f"已存在：{new}")
            return
        if self._root_for_opt(new) is None:
            self._error("目标目录不在已配置的根目录下，请先把它添加为外部目录")
            return
        old_root = self._root_for(old)
        old_rel = old.relative_to(old_root).as_posix()
        try:
            shutil.move(str(old), str(new))
        except OSError as exc:
            self._error(f"移动失败：{exc}")
            return
        new_root = self._root_for(new)
        new_rel = new.relative_to(new_root).as_posix()

        def work(conn):
            rows = db.rows(
                conn,
                "select file_id, rel_path from category.file where root_key = %s",
                (str(old_root),),
            )
            for row in rows:
                rel = row["rel_path"]
                if rel != old_rel and not rel.startswith(old_rel + "/"):
                    continue
                suffix = rel[len(old_rel):].lstrip("/")
                moved = new_rel + ("/" + suffix if suffix else "")
                db.rows(
                    conn,
                    "update category.file set root_key = %s, rel_path = %s where file_id = %s",
                    (str(new_root), moved, row["file_id"]),
                )

        self._run(work, success=f"已移动目录：{new}")
        self._schedule_semantic_refresh()

    def _rename_dir(self, entry: dict[str, Any]) -> None:
        self._form(
            "重命名目录",
            [("新目录名", entry["name"])],
            lambda values: self._do_rename_dir(entry, values["新目录名"]),
        )

    def _do_rename_dir(self, entry: dict[str, Any], new_name: str) -> None:
        new_name = new_name.strip()
        if not new_name or new_name == entry["name"]:
            return
        old = Path(entry["path"])
        if old == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能重命名")
            return
        new = old.with_name(new_name)
        if new.exists():
            self._error(f"已存在：{new}")
            return
        root = self._root_for(old)
        old_rel = old.relative_to(root)
        new_rel = new.relative_to(root)
        try:
            old.rename(new)
        except OSError as exc:
            self._error(f"重命名失败：{exc}")
            return
        def work(conn):
            actions.move_tree_records(conn, root, old_rel, new_rel)
        self._run(work, success=f"已重命名目录：{new_name}")

    def _unregister_dir(self, entry: dict[str, Any]) -> None:
        path = Path(entry["path"]).resolve()
        if path == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能注销")
            return
        targets: list[tuple[Path, str, int]] = []
        try:
            with db.connect() as conn:
                for root, rel in self._registration_targets(path):
                    n = actions.count_tree_records(conn, root, rel)
                    if n:
                        targets.append((root, rel, n))
        except Exception as exc:
            self._error(f"统计登记文件失败：{exc}")
            return
        count = sum(item[2] for item in targets)
        if count == 0:
            self.status.set_text("该目录下没有已登记文件")
            return
        removed: list[int] = []

        def work(conn):
            for root, rel, _n in targets:
                removed.extend(actions.unregister_tree_records(conn, root, rel))

        def apply():
            if self._run(work):
                self._forget_vectors(file_ids=removed)
                self.status.set_text(f"已注销 {len(removed)} 个文件：{entry['name']}")

        self._confirm(
            "注销目录",
            f"将注销「{entry['name']}」及其子目录中的 {count} 个已登记文件。\n"
            "磁盘文件与目录都会保留，可随时重新登记。",
            apply,
        )

    def _delete_dir(self, entry: dict[str, Any]) -> None:
        path = Path(entry["path"])
        if path == service.MANAGED_ROOT.resolve():
            self._error("受管根目录不能删除")
            return
        def really():
            import shutil
            targets = self._registration_targets(path)
            removed: list[int] = []

            def work(conn):
                for root, rel in targets:
                    removed.extend(actions.delete_tree_records(conn, root, rel))

            if not self._run(work):
                return
            self._forget_vectors(file_ids=removed)
            try:
                shutil.rmtree(path)
            except OSError as exc:
                self._error(f"删除目录失败：{exc}")
                return
            self.refresh()
        self._confirm(
            "删除目录",
            f"{path} 及其中的所有文件、子目录都会被删除并注销，不能撤销。",
            really,
        )

    def _remove_root(self, path: str) -> None:
        self.config.remove_real_root(path)
        try:
            self.config.save()
        except Exception as exc:
            self._error(f"配置保存失败：{exc}")
            return
        self.expanded.discard(str(Path(path).resolve()))
        self.refresh()

    def _on_close(self, *_args) -> bool:
        return False


class App(Gtk.Application):
    def __init__(self) -> None:
        app_id = APP_ID
        if "--selftest" in sys.argv:
            app_id = f"{APP_ID}.selftest.t{os.getpid():x}"
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: Window | None = None
        self.demo_search = ""
        self._pending_search = ""
        if "--search" in sys.argv:
            index = sys.argv.index("--search")
            if index + 1 < len(sys.argv):
                self.demo_search = sys.argv[index + 1]

    def do_activate(self) -> None:
        if self.window is None:
            self.window = Window(self)
        self.window.present()
        if "--opener-demo" in sys.argv:
            GLib.timeout_add(400, self._opener_demo)
        if "--tag-demo-confirm" in sys.argv:
            self.window._confirm_similar = lambda name, candidates: True
        if "--tag-demo" in sys.argv or "--tag-demo-confirm" in sys.argv:
            GLib.timeout_add(500, self._tag_demo)
        if "--right" in sys.argv or "--right-detail" in sys.argv:
            self.window.btn_right.set_active(True)
        if "--right-detail" in sys.argv:
            self.window._set_right_mode("detail")
        if "--plugin" in sys.argv:
            self.window.btn_plugin.set_active(True)
        if "--rename-demo" in sys.argv:
            GLib.timeout_add(300, lambda: (self.window._do_rename_virtual(1, "微积分"), False)[1])
        if "--add-rel" in sys.argv:
            mode = 0
            if "--add-mode" in sys.argv:
                mode = int(sys.argv[sys.argv.index("--add-mode") + 1])
            GLib.timeout_add(300, lambda: (self.window._add_dialog("relation", mode), False)[1])
        elif "--add" in sys.argv:
            GLib.timeout_add(300, lambda: (self.window._add_dialog(), False)[1])
        if "--settings" in sys.argv:
            GLib.timeout_add(300, self._open_settings)
        if "--open-tag" in sys.argv:
            index = sys.argv.index("--open-tag")
            if index + 1 < len(sys.argv):
                GLib.timeout_add(300, lambda tid=int(sys.argv[index + 1]): (self.window._open_tag(tid), False)[1])
        if "--open-file" in sys.argv:
            index = sys.argv.index("--open-file")
            if index + 1 < len(sys.argv):
                GLib.timeout_add(300, lambda fid=int(sys.argv[index + 1]): (self.window._open_file(fid), False)[1])
        if "--editor" in sys.argv:
            index = sys.argv.index("--editor")
            if index + 1 < len(sys.argv):
                path = sys.argv[index + 1]
                GLib.timeout_add(300, lambda p=path: (self.window._open_editor(p), False)[1])
        if "--multae" in sys.argv:
            index = sys.argv.index("--multae")
            if index + 1 < len(sys.argv):
                path = sys.argv[index + 1]
                GLib.timeout_add(300, lambda p=path: (self.window._open_multae(p), False)[1])
        if "--positions" in sys.argv:
            index = sys.argv.index("--positions")
            if index + 1 < len(sys.argv):
                for key in sys.argv[index + 1].split(","):
                    self.window._activate_kinds([key.strip()])
                self.window.search_gear.set_active(True)
        if "--reindex" in sys.argv:
            self.window._semantic_backfill(force=True)
        if "--semantic" in sys.argv:
            self.window.semantic_star.set_active(True)
        if self.demo_search:
            enabled = bool(self.window.config.data.get("semantic", {}).get("enabled"))
            indexed = bool(self.window.config.data.get("semantic", {}).get("indexed"))
            if enabled and not indexed and self.window.semantic_star.get_sensitive():
                self._pending_search = self.demo_search
            else:
                self._run_demo_search()
        if "--selftest" in sys.argv:
            GLib.timeout_add(400, self._selftest)
        else:
            GLib.timeout_add(800, self._auto_backfill)

    def _opener_demo(self) -> bool:
        assert self.window is not None
        path = Path("/tmp/category-opener-demo.md")
        path.write_text("demo", encoding="utf-8")
        self.window._open_external(path, "text/markdown")
        return False

    def _tag_demo(self) -> bool:
        assert self.window is not None
        self.window._add_virtual_root()
        return False

    def _run_demo_search(self) -> bool:
        assert self.window is not None
        self.window.btn_search.set_active(True)
        self.window.search_entry.set_text(self.demo_search)
        self.window._do_search()
        return False

    def _auto_backfill(self) -> bool:
        assert self.window is not None
        if time.monotonic() < getattr(self.window, "_semantic_backoff_until", 0.0):
            return False
        cfg = self.window.config
        state = semantic.status(cfg)
        enabled = bool(cfg.data.get("semantic", {}).get("enabled"))
        indexed = bool(cfg.data.get("semantic", {}).get("indexed"))
        if state["available"] and enabled:
            if not indexed or semantic.count(cfg) == 0:
                self.window._semantic_backfill()
            else:
                self.window._semantic_prune()
        return False

    def _open_settings(self) -> bool:
        assert self.window is not None
        self.window._settings()
        return False

    def _selftest(self) -> bool:
        GLib.timeout_add(20000, self.quit)
        assert self.window is not None
        w = self.window
        w.refresh()
        try:
            w._pick_file(Gtk.Entry())
            raise AssertionError("空输入应拒绝")
        except actions.ActionError:
            pass
        dlg = w._add_dialog("relation", 1)
        assert dlg is not None
        dlg.close()
        assert w.config.opener_for("text/markdown", ".md") is None
        w.config.set_opener("md", "code")
        assert (w.config.opener_for("text/markdown", ".md") or {}).get("command") == "code"
        w.config.remove_opener("md")
        w.config.add_opener("md", "true")
        w.config.add_opener("md", "false")
        assert [x["command"] for x in w.config.openers_for("text/markdown", ".md")] == ["true", "false"]
        w.config.move_opener(0, 1)
        assert [x["command"] for x in w.config.openers_for("text/markdown", ".md")] == ["false", "true"]
        indices = [i for i, x in enumerate(w.config.data["openers"]) if x["mime"] == "md"]
        assert w._reorder_opener_drop(w.config, "md", indices[1], indices[0], False)
        assert [x["command"] for x in w.config.openers_for("text/markdown", ".md")] == ["true", "false"]
        w.config.add_opener_group("empty-test")
        assert "empty-test" in w.config.opener_keys()
        w.config.remove_opener("md")
        assert "md" in w.config.opener_keys()
        try:
            cfg.normalize_opener_key("bad key")
            raise AssertionError("非法 opener 键应被拒绝")
        except ValueError:
            pass
        assert w.tb_left.get_visible(), "标题栏左段应显示"
        w._show_left(False)
        assert not w.tb_left.get_visible(), "标题栏左段应随左栏收起"
        w._show_left(True)
        assert w.tb_left.get_visible(), "标题栏左段应随左栏展开"
        merged_tags = w._merge_tag_entries(
            [{"tag_id": 1, "tag_name": "x"}],
            [{"tag_id": 1, "tag_name": "x"}],
            [{"id": 1, "score": 0.4}],
            [{"id": 1, "score": 0.6}],
            {1: "x"},
        )
        assert len(merged_tags) == 1, "同一标签应合并为一条结果"
        assert merged_tags[1]["badges"] == [
            "名称匹配", "备注匹配", "名称语义匹配 40.0%", "备注语义匹配 60.0%"
        ], merged_tags[1]["badges"]
        merged_files = w._merge_file_entries(
            [{"file_id": 2, "original_name": "a.md", "rel_path": "a.md"}],
            [{"id": 2, "text": "a.md", "score": 0.5}],
        )
        assert len(merged_files) == 1, "同一文件应合并为一条结果"
        assert merged_files[2]["badges"] == ["匹配", "语义匹配 50.0%"], merged_files[2]["badges"]
        sample_basic = {
            "files": [{"file_id": 1, "original_name": "a.md", "rel_path": "a.md"}],
            "tags_name": [],
            "tags_info": [],
        }
        def find_expanders(widget):
            found = []
            child = widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Expander):
                    found.append(child)
                found.extend(find_expanders(child))
                child = child.get_next_sibling()
            return found

        w._render_search_results(sample_basic, [], [], [])
        expanders = find_expanders(w.stack.get_visible_child())
        assert len(expanders) >= 2, "搜索结果应有可展分区"
        files_exp, tags_exp = expanders[0], expanders[1]
        assert files_exp.get_expanded(), "有结果的分区应默认展开"
        assert not tags_exp.get_expanded(), "空分区应默认收起"
        files_exp.set_expanded(False)
        w._render_search_results(sample_basic, [], [], [])
        expanders = find_expanders(w.stack.get_visible_child())
        assert not expanders[0].get_expanded(), "收起状态应在重绘后保留"
        assert service.MANAGED_ROOT.resolve() not in w._visible_root_paths(), "受管根不应出现在实目录栏"
        w._apply_positions([])
        assert w._selected_positions() == []
        w._activate_kinds(["file_tag"])
        assert w._selected_positions() == ["file_tag"], "点击 file 组件应选中 (file, tag)"
        assert w.position_buttons["file_tag:file"].get_active()
        w.position_buttons["file_tag:file"].set_active(False)
        w.position_buttons["file_tag:tag"].set_active(False)
        assert w._selected_positions() == [], "两个组件都取消后应回到未选"
        w._apply_positions(["file_file_tag"])
        assert w._selected_positions() == ["file_file_tag"]
        assert w.position_buttons["file_file_tag:rel"].get_active()
        assert w.position_buttons["file_file_tag:src"].get_label() == "source file"
        assert w.position_buttons["tag_tag_tag:dst"].get_label() == "destination tag"
        w._apply_positions([])
        field = w._candidate_entry("tag")
        assert field._scroller is not None and field._entry is not None
        assert field._expand_btn is not None, "候选字段应有展开按钮"
        try:
            w._pick_tag(field)
            raise AssertionError("未选择时不应通过")
        except actions.ActionError:
            pass
        w._select_candidate(field, 7, "候选")
        assert w._pick_tag(field) == 7
        assert not field._scroller.get_visible(), "选中后候选列表应收起"
        def find_buttons(widget):
            found = []
            child = widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Button):
                    found.append(child)
                found.extend(find_buttons(child))
                child = child.get_next_sibling()
            return found

        tip_basic = dict(sample_basic)
        tip_basic["tags_name"] = [{"tag_id": 1, "tag_name": "t", "tag_info": "备注"}]
        w._render_search_results(tip_basic, [], [], [])
        tips = [
            b.get_tooltip_text()
            for b in find_buttons(w.stack.get_visible_child())
            if b.get_tooltip_text()
        ]
        assert any("备注：" in tip for tip in tips), "标签搜索结果应有名称与备注提示"
        live_trees = w.config.data.get("search_trees", [])
        dirty = [{"id": "n1", "query": "x", "children": [{"id": "n2", "query": "y", "children": []}]}]
        dirty[0]["children"][0]["parent_node"] = dirty[0]
        w.config.data["search_trees"] = dirty
        w.config.save()
        assert "parent_node" not in w.config.path.read_text(), "保存配置不应写入循环引用"
        w.config.data["search_trees"] = live_trees
        w.config.save()
        with db.connect() as conn:
            assert set(service.rename_impact(conn, "file", 1)) == {"file_tag", "file_rel_out", "file_rel_in"}
            assert set(service.rename_impact(conn, "tag", 1)) == {
                "file_tag", "tag_rel_out", "tag_rel_in", "tag_rel_rel", "file_rel_rel"
            }
        assert w.crumb.get_text()
        file_row = next(
            (r for r in w.rows if getattr(r, "entry", None) and not r.entry["is_dir"]),
            None,
        )
        if file_row is not None:
            w.open_entry(file_row.entry, new_tab=True)
            assert w.tabs, "标签页没有建立"
            while w.tabs:
                w._close_tab(0)
            assert w.current_tab == -1
            assert w.stack.get_visible_child_name() == "blank"
        w.btn_search.set_active(True)
        w.search_entry.set_text("x")
        w._do_search()
        assert w.left_stack.get_visible_child_name() == "search"
        assert w.search_nodes, "搜索树没有节点"
        search_tabs = [t for t in w.tabs if t.get("search")]
        assert len(search_tabs) == 1, "搜索结果应占用一个标签页"
        w.search_entry.set_text("y")
        w._do_search()
        assert len([t for t in w.tabs if t.get("search")]) == 1, "重复搜索应复用结果标签页"
        assert w.tabs[w.current_tab]["title"].endswith("y")
        node = w.search_nodes[0]
        w._add_child_node(node)
        assert node["children"]
        w._fork_node(node)
        assert len(w.search_nodes) >= 2
        child = node["children"][0]
        child["_results"] = {"basic": [], "related": []}
        w._invalidate_search_cache()
        assert "_results" not in child
        w._assemble_parent_links()
        w._save_search_tree()
        assert "parent_node" not in Path(w.config.path).read_text(), "搜索树不应写入 UI 父引用"
        w._load_node(child)
        w.search_entry.set_text("y")
        w._do_search()
        assert w.current_search_node is child
        assert child.get("parent_node") is node
        assert child.get("_results") is not None
        assert w.config.data["search_trees"], "搜索树没有写入配置"
        w.btn_dir.set_active(True)
        assert w._similar_tags("不存在的名字") == []
        w.btn_plugin.set_active(True)
        assert w.left_stack.get_visible_child_name() == "plugin"
        w.btn_dir.set_active(True)
        w._open_tag(1)
        w._open_tag(2)
        assert w.btn_refresh.get_sensitive(), "刷新按钮应可用"
        w._refresh_current_tab()
        assert w.btn_refresh.get_sensitive(), "刷新后刷新按钮应仍可用"
        first_chip = w.tabbar.get_first_child()
        assert first_chip is not None and first_chip.has_css_class("tab-chip")
        w._set_right_mode("detail")
        assert w.right_detail.get_first_child() is not None, "标签页详情为空"

        def find_self_ref(widget):
            if isinstance(widget, Gtk.Label) and widget.has_css_class("self-ref"):
                return True
            child = widget.get_first_child()
            while child is not None:
                if find_self_ref(child):
                    return True
                child = child.get_next_sibling()
            return False

        probe = Gtk.Box()
        w._append_edges(
            probe, "出边",
            [{"rel_name": "rel", "other_id": 1, "other_name": "other"}],
            "tag", self_id=9, self_name="self", outgoing=True,
        )
        assert find_self_ref(probe), "详情边应高亮本条实体"
        def find_jump_target(widget):
            if isinstance(widget, Gtk.Label) and widget.has_css_class("jump-target"):
                return True
            child = widget.get_first_child()
            while child is not None:
                if find_jump_target(child):
                    return True
                child = child.get_next_sibling()
            return False
        assert find_jump_target(probe), "详情边应加粗跳转目标"
        probe2 = Gtk.Box()
        w._relation_type_section(
            probe2, "作为关系",
            [{"src_id": 1, "src_name": "a", "dst_id": 2, "dst_name": "b"}],
            "tag", rel_name="self",
        )
        assert find_self_ref(probe2), "作为关系的三元组应高亮本条实体"
        w._set_right_mode("graph")
        doomed = w._new_node("selftest-doom")
        w.search_nodes.append(doomed)
        w._delete_search_node(doomed)
        assert doomed not in w.search_nodes, "搜索节点未删除"
        assert w.btn_back.get_sensitive(), "后退按钮应可用"
        w._go_history(-1)
        assert w.tabs[w.current_tab]["hindex"] == 0
        w._go_history(1)
        assert w.tabs[w.current_tab]["hindex"] == 1
        for n in range(20):
            w._open_tag(100 + n)
        assert len(w.tabs) <= 15, "标签页超过上限"
        assert not w.semantic_star.get_sensitive()
        assert "不可用" in (w.semantic_star.get_tooltip_text() or "")
        if len(w.tabs) >= 15:
            w._close_tab(len(w.tabs) - 1)
        w._settings()
        assert any(tab["key"] == "settings" for tab in w.tabs), "设置标签页没有打开"
        assert w.tabs[w.current_tab]["key"] == "settings", "设置标签页没有切换"
        w._refresh_current_tab()
        assert w.tabs[w.current_tab]["key"] == "settings", "设置页刷新后不应丢失"
        w._settings()
        assert sum(tab["key"] == "settings" for tab in w.tabs) == 1, "设置标签页重复"
        from . import markdown_render, vim

        body = markdown_render.render_body("**粗体** $a^2$\n\n```cpp\nint main() {}\n```")
        assert "<strong>" in body and 'data-tex="a^2"' in body, "Markdown 渲染不完整"
        assert 'class="code-block"' in body and 'class="kt"' in body, "代码块没有语法高亮"
        inline = markdown_render.render_body(
            "before {{multae:7}} after", {7: ("image/png", b"\x89PNG")}
        )
        assert 'class="multae-embed-image"' in inline, "内联图片没有渲染"
        sized = markdown_render.render_body(
            "{{multae:7|w=320|align=center}}", {7: ("image/png", b"\x89PNG")}
        )
        assert "align-center" in sized and "width:320px" in sized, "内联图片元数据没有渲染"
        assert "multae-resize-handle" in sized, "内联图片没有缩放手柄"
        video = markdown_render.render_body(
            "{{multae:8}}", {8: ("video/mp4", b"fake")}
        )
        assert '<video class="multae-embed-video"' in video, "内联视频没有渲染"
        assert 'data-multae-b64="ZmFrZQ=="' in video, "内联视频没有使用 Blob 数据"
        assert "multae-video-poster" in video, "内联视频没有封面遮罩"
        view = Gtk.TextView()
        engine = vim.VimEngine(view)
        view.get_buffer().set_text("one\ntwo\n")
        view.get_buffer().place_cursor(view.get_buffer().get_start_iter())
        engine.handle_key("d")
        engine.handle_key("d")
        assert view.get_buffer().get_text(
            view.get_buffer().get_start_iter(), view.get_buffer().get_end_iter(), False
        ) == "two\n", "Vim dd 失败"
        view.get_buffer().set_text("one two three")
        view.get_buffer().place_cursor(view.get_buffer().get_start_iter())
        for key in ("d", "2", "w"):
            engine.handle_key(key)
        assert view.get_buffer().get_text(
            view.get_buffer().get_start_iter(), view.get_buffer().get_end_iter(), False
        ) == "three", "Vim d2w 失败"
        view.get_buffer().set_text("one two")
        view.get_buffer().place_cursor(view.get_buffer().get_start_iter())
        for key in ("c", "i", "w"):
            engine.handle_key(key)
        view.get_buffer().insert(view.get_buffer().get_iter_at_mark(view.get_buffer().get_insert()), "X")
        for key in ("Escape", "w", "."):
            engine.handle_key(key)
        assert view.get_buffer().get_text(
            view.get_buffer().get_start_iter(), view.get_buffer().get_end_iter(), False
        ) == "X X", "Vim ciw/重复失败"
        settings_page = w._settings_page()
        settings_expanders = find_expanders(settings_page)
        assert len(settings_expanders) >= 5, "设置页应按功能分组为可展栏"
        assert any(
            (expander.get_label() or "") == "快捷键" for expander in settings_expanders
        ), "设置页应有快捷键分组"
        assert w._normalize_shortcut_input("Ctrl+E") == "<Control>e"
        assert w._normalize_shortcut_input("Ctrl+Shift+R") == "<Shift><Control>r"
        assert w._normalize_shortcut_input("E") is None, "无修饰键的字母不应作为全局快捷键"
        assert 1 <= w.config.multae_history_versions <= 20
        assert 1 <= w.config.multae_history_days <= 90
        assert w._shortcut_matches(
            "toggle_editor", Gdk.KEY_e, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+E 应匹配展开编辑器"
        assert w._shortcut_matches(
            "refresh_page", Gdk.KEY_r, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+R 应匹配刷新"
        # _replace_current must not keep a stale editor/multae path, otherwise
        # opening the same file from a content page finds the wrong tab.
        w._new_tab("probe", "file", Gtk.Label(label="probe"))
        probe_tab = w.tabs[w.current_tab]
        probe_tab["editor"] = object()
        probe_tab["editor_path"] = "/tmp/stale.md"
        probe_tab["multae"] = object()
        probe_tab["multae_path"] = "/tmp/stale.multae"
        w._replace_current("probe2", "file", Gtk.Label(label="probe2"))
        probe_tab = w.tabs[w.current_tab]
        assert all(
            key not in probe_tab
            for key in ("editor", "editor_path", "multae", "multae_path")
        ), "替换标签页时应清除旧编辑器引用"
        w._close_tab(w.current_tab)
        print("selftest ok")
        self.quit()
        return False


def main() -> int:
    service.ensure_managed_dirs()
    app = App()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
