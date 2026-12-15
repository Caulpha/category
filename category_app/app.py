"""GTK4 窗口（M1）：目录页 + 中栏标签页 + 文件页/标签页。

左栏是目录，中栏是标签页与页面，右栏留空。所有数据都走 service，
界面不写 SQL。
"""

from __future__ import annotations

import copy
import os
import shutil
import sys
import tempfile
import time
import weakref
from pathlib import Path
from typing import Any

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
from . import diagnostics  # noqa: E402
from .app_selftest import AppSelfTestMixin  # noqa: E402
from .app_commands import CommandsMixin  # noqa: E402
from .app_content import ContentActionsMixin  # noqa: E402
from .app_host import WindowHost  # noqa: E402,F401
from .app_detail import DetailSectionsMixin  # noqa: E402
from .app_plugins import PluginPagesMixin  # noqa: E402
from .import_ui import ImportMixin  # noqa: E402
from . import actions, backup, db, history, notes, openers, operations, search_results, semantic, service  # noqa: E402
from .command_palette import CommandPalette  # noqa: E402
from .commands import CommandRegistry  # noqa: E402
from .dialogs import DialogsMixin  # noqa: E402
from .menus import MenusMixin  # noqa: E402
from .migrate import apply_migrations  # noqa: E402
from .directory_actions import DirectoryActionsMixin  # noqa: E402
from .file_actions import FileActionsMixin  # noqa: E402
from .page_side import PageSide  # noqa: E402
from .pages import PagesMixin  # noqa: E402
from .search_page import SearchPageMixin  # noqa: E402
from .shell import (  # noqa: E402
    ShellMixin,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
)
from .workspace import WorkspaceState  # noqa: E402
from .sidebar import SidebarMixin  # noqa: E402
from .tabs import TabsMixin  # noqa: E402
from .virtual_dirs import VirtualDirsMixin  # noqa: E402
from .plugin_api import PluginManager  # noqa: E402
from .settings_page import SettingsPageMixin  # noqa: E402

GLib.set_prgname("category")

APP_ID = os.environ.get("CATEGORY_GUI_APP_ID", "local.category.dev")


class Window(
    ContentActionsMixin,
    CommandsMixin,
    PluginPagesMixin,
    DetailSectionsMixin,
    ShellMixin,
    VirtualDirsMixin,
    SearchPageMixin,
    SidebarMixin,
    TabsMixin,
    PagesMixin,
    SettingsPageMixin,
    FileActionsMixin,
    ImportMixin,
    DialogsMixin,
    DirectoryActionsMixin,
    MenusMixin,
    Gtk.ApplicationWindow,
):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="category")
        self.set_default_size(1280, 800)
        self.set_size_request(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.config = cfg.Config()
        self.history = history.HistoryStore()
        self.workspace = WorkspaceState(
            current_dir=service.MANAGED_ROOT,
            expanded={str(service.MANAGED_ROOT.resolve())},
            section_open={"real": True, "virtual": True, "graph": True, "recent": True},
        )
        self._tag_note_editors: list[weakref.ReferenceType[Any]] = []
        self._page_seq = 0
        self._suppress_select = False
        self._row_reconciler: Any = None
        self._commands = CommandRegistry()
        self._command_palette: CommandPalette | None = None
        self._plugin_manager = PluginManager(self._commands)
        self._plugins_loaded = False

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
            ".batch-row { padding: 3px 8px; border-radius: 6px; }\n"
            ".batch-row:checked { background-image: none; background-color: alpha(#3584e4, 0.28); }\n"
            ".chip.batch-selected { background-image: none; background-color: alpha(#3584e4, 0.28); }\n"
            "popover.app-menu { background-color: @theme_bg_color; color: @theme_fg_color; }\n"
            "popover.app-menu button { color: @theme_fg_color; }\n"
            "popover.app-menu button:hover { color: @theme_fg_color; }"
        )
        display = Gdk.Display.get_default()
        self._font_provider = Gtk.CssProvider()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._font_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
        self._apply_font_size()
        self._build_titlebar()
        self._build_body()
        self._register_commands()
        self._shortcut_controller = Gtk.EventControllerKey()
        self._shortcut_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._shortcut_controller.connect("key-pressed", self._on_app_shortcut)
        self.add_controller(self._shortcut_controller)
        self._save_controller = Gtk.EventControllerKey()
        self._save_controller.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        self._save_controller.connect("key-pressed", self._on_save_shortcut)
        self.add_controller(self._save_controller)
        self.connect("close-request", self._on_close)
        self.refresh()

    # -- workspace state ------------------------------------------------
    @property
    def tabs(self) -> list[dict[str, Any]]:
        return self.workspace.tabs

    @property
    def current_tab(self) -> int:
        return self.workspace.current_tab

    @current_tab.setter
    def current_tab(self, value: int) -> None:
        self.workspace.current_tab = value

    # -- 应用快捷键 ---------------------------------------------------


    # -- 标题栏 -------------------------------------------------------
    def _section_row(
        self,
        text: str,
        depth: int,
        key: str | None = None,
        on_add=None,
        on_new=None,
        on_clear=None,
    ) -> None:
        ident = f"section:{key or text}"
        fingerprint = (
            text,
            depth,
            key,
            self.workspace.section_open.get(key, True) if key else None,
            on_new is not None,
            on_add is not None,
            on_clear is not None,
        )
        row = self._take_row(ident, fingerprint)
        if row is not None:
            self._append_row(row)
            return
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        row.set_selectable(False)
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        box.set_margin_start(6 + depth * 16)
        box.set_margin_top(6)
        box.set_margin_bottom(2)
        if key is not None:
            arrow = Gtk.Button(label="▾" if self.workspace.section_open.get(key, True) else "▸")
            arrow.add_css_class("flat")
            arrow.set_can_focus(False)
            arrow.connect("clicked", lambda _b, k=key: self._toggle_section(k))
            box.append(arrow)
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("heading")
        label.set_hexpand(True)
        box.append(label)
        if on_clear is not None:
            clear = Gtk.Button(label="清空")
            clear.add_css_class("flat")
            clear.set_tooltip_text("清空最近打开记录")
            clear.set_can_focus(False)
            clear.connect("clicked", lambda _b, fn=on_clear: fn())
            box.append(clear)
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
        row._sidebar_key = ident  # type: ignore[attr-defined]
        row._sidebar_fp = fingerprint  # type: ignore[attr-defined]
        self._append_row(row)

    def _toggle_section(self, key: str) -> None:
        self.workspace.section_open[key] = not self.workspace.section_open.get(key, True)
        self._render_tree()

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


    def _open_tag(self, tag_id: int) -> None:
        self._navigate_to({"kind": "tag", "id": tag_id}, new_tab=False)

    def _open_editor(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        self._remember_recent_file(target, Path(target).name, self.file_id_for_path(target))
        for index, tab in enumerate(self.workspace.tabs):
            if tab.get("editor_path") == target:
                self._switch_tab(index)
                self._set_current_graph_spec(self._graph_spec_for_path(target))
                return
        from .editor import CarpeEditor

        page = CarpeEditor(self, Path(target))
        before = self.workspace.tab_count()
        self._new_tab(page.tab_title(), f"editor:{target}", page)
        if self.workspace.tab_count() == before:
            return
        tab = self.workspace.current()
        if tab is None:
            return
        tab["editor_path"] = target
        tab["editor"] = page
        page.on_title_changed = lambda title, p=target: self._set_editor_tab_title(p, title)
        self._set_editor_tab_title(target, page.tab_title())
        self._set_current_graph_spec(self._graph_spec_for_path(target))

    def _graph_spec_for_path(self, path: Path | str) -> dict[str, Any] | None:
        file_id = self.file_id_for_path(path)
        if file_id is None:
            return None
        return {"kind": "file", "id": file_id}

    def _set_editor_tab_title(self, path: str, title: str) -> None:
        for tab in self.workspace.tabs:
            if tab.get("editor_path") == path:
                tab["title"] = title
                self._refresh_tabbar()
                return

    def _multae_detail_side(self, page):
        """The file detail side for a .multae page, when it is registered."""
        file_id = getattr(getattr(page, "session", None), "file_id", None)
        if file_id is None:
            return None
        try:
            return self._file_page_side(int(file_id))
        except Exception:
            return None

    def _multae_graph_spec(self, page) -> dict[str, Any] | None:
        file_id = getattr(getattr(page, "session", None), "file_id", None)
        if file_id is None:
            path = getattr(page, "path", None)
            if path is not None:
                return self._graph_spec_for_path(path)
            return None
        return {"kind": "file", "id": int(file_id)}

    def _open_multae(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        self._remember_recent_file(target, Path(target).name, self.file_id_for_path(target))
        for index, tab in enumerate(self.workspace.tabs):
            if tab.get("multae_path") == target:
                page = tab.get("multae")
                if page is not None:
                    try:
                        page.reload_if_changed(force=True)
                    except Exception as exc:
                        self._error(f"重新载入 .multae 失败：{exc}")
                    side = self._multae_detail_side(page)
                    if side is not None:
                        tab["side"] = side
                    tab["graph_spec"] = self._multae_graph_spec(page)
                self._switch_tab(index)
                self._refresh_graph()
                return
        try:
            from .multae_view import MultaeView

            page = MultaeView(
                self,
                Path(target),
                plugin_actions=self._plugin_manager.multae_actions.all(),
            )
        except Exception as exc:
            self._error(f"打开 .multae 失败：{exc}")
            return
        side = self._multae_detail_side(page)
        before = self.workspace.tab_count()
        self._new_tab(page.tab_title(), f"multae:{target}", page, side=side)
        if self.workspace.tab_count() == before:
            return
        tab = self.workspace.current()
        if tab is None:
            return
        tab["multae_path"] = target
        tab["multae"] = page
        page.on_title_changed = lambda title, page=page: self._set_multae_tab_title(page, title)
        page.on_path_changed = lambda path, page=page: self._set_multae_tab_path(page, path)
        self._set_multae_tab_title(page, page.tab_title())
        tab["graph_spec"] = self._multae_graph_spec(page)
        self._refresh_graph()

    def _set_multae_tab_title(self, page, title: str) -> None:
        for tab in self.workspace.tabs:
            if tab.get("multae") is page:
                tab["title"] = title
                self._refresh_tabbar()
                return

    def _set_multae_tab_path(self, page, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for tab in self.workspace.tabs:
            if tab.get("multae") is page:
                tab["multae_path"] = target
                tab["key"] = f"multae:{target}"
                tab["title"] = page.tab_title()
                tab["graph_spec"] = self._multae_graph_spec(page)
                self._refresh_tabbar()
                self._refresh_graph()
                return

    def _request_close_multae(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.workspace.tabs):
            if tab.get("multae_path") == target:
                self._close_tab(index)
                return

    def _force_close_multae(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.workspace.tabs):
            if tab.get("multae_path") == target:
                self._close_tab_now(index)
                return

    def _request_close_editor(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.workspace.tabs):
            if tab.get("editor_path") == target:
                self._close_tab(index)
                return

    def _force_close_editor(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
        for index, tab in enumerate(self.workspace.tabs):
            if tab.get("editor_path") == target:
                self._close_tab_now(index)
                return

    def _open_file(self, file_id: int) -> None:
        self._navigate_to({"kind": "file", "id": file_id}, new_tab=False)

    def _open_file_new_tab(self, file_id: int) -> None:
        self._navigate_to({"kind": "file", "id": file_id}, new_tab=True)

    def _open_tag_new_tab(self, tag_id: int) -> None:
        self._navigate_to({"kind": "tag", "id": tag_id}, new_tab=True)

    def _refresh_search_tab(self) -> None:
        if self._search_tab_current():
            self._do_search(force=True)

    def _show_search_tab(self, page: Gtk.Widget, title: str) -> None:
        for index, tab in enumerate(self.workspace.tabs):
            if tab.get("search"):
                old = tab["page"]
                name = self._unique_name()
                self.stack.add_named(page, name)
                if old.get_parent() is self.stack:
                    self.stack.remove(old)
                tab.update(
                    {
                        "title": title,
                        "page": page,
                        "name": name,
                        "key": "search",
                        "side": None,
                        "on_refresh": self._refresh_search_tab,
                    }
                )
                self.workspace.select_tab(index)
                self.stack.set_visible_child_name(name)
                self._refresh_tabbar()
                return
        before = self.workspace.tab_count()
        self._new_tab(title, "search", page, on_refresh=self._refresh_search_tab)
        if self.workspace.tab_count() == before:
            self._replace_current(
                title, "search", page, side=None, on_refresh=self._refresh_search_tab
            )
        for tab in self.workspace.tabs:
            tab["search"] = False
        current = self.workspace.current()
        if current is not None:
            current["search"] = True

    def _search_tab_current(self) -> bool:
        tab = self.workspace.current()
        return bool(tab and tab.get("search"))


    # -- 目录动作 -----------------------------------------------------
    def _after_write(self, success: str | None = None) -> bool:
        self._invalidate_search_cache()
        self.refresh()
        tab = self.workspace.current()
        history = tab.get("history") if tab else None
        index = tab.get("hindex", -1) if tab else -1
        if history and 0 <= index < len(history):
            spec = history[index]
            if isinstance(spec, dict) and spec.get("kind") in {"file", "tag"}:
                self._refresh_spec_tab()
        self._refresh_right_detail()
        self._schedule_semantic_refresh()
        if success:
            self.status.set_text(success)
        return True

    def _refresh_multae_plugin_actions(self) -> None:
        for tab in self.workspace.tabs:
            page = tab.get("multae")
            refresh = getattr(page, "refresh_plugin_actions", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    continue

    def _run_operation(self, operation, success: str | None = None) -> bool:
        """Run an operation that owns its transaction; the UI only shows values."""
        try:
            operation()
        except Exception as exc:
            self._error(str(exc))
            return False
        return self._after_write(success)

    def _invalidate_search_cache(self) -> None:
        def walk(node: dict[str, Any]) -> None:
            for key in ("_results", "_own_results", "_own_key"):
                node.pop(key, None)
            for child in node.get("children", []):
                walk(child)

        for node in self.search.nodes:
            walk(node)
        for node in self.config.data.get("search_trees", []):
            walk(node)

    def _on_close(self, *_args) -> bool:
        self._plugin_manager.close()
        return False


class App(AppSelfTestMixin, Gtk.Application):
    def __init__(self) -> None:
        app_id = APP_ID
        if "--selftest" in sys.argv:
            app_id = f"{APP_ID}.selftest.t{os.getpid():x}"
        super().__init__(application_id=app_id, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: Window | None = None
        self._startup_failed = False
        self.demo_search = ""
        self._pending_search = ""
        if "--search" in sys.argv:
            index = sys.argv.index("--search")
            if index + 1 < len(sys.argv):
                self.demo_search = sys.argv[index + 1]

    def _show_startup_error(self, message: str, hint: str | None = None) -> None:
        window = Gtk.ApplicationWindow(application=self, title="category 无法启动")
        window.set_default_size(560, 220)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(18)
        box.set_margin_end(18)
        label = Gtk.Label(label=message, xalign=0, selectable=True, wrap=True)
        box.append(label)
        hint = Gtk.Label(
            label=hint or "正常升级请运行：python -m category_app.migrate",
            xalign=0,
            selectable=True,
        )
        hint.add_css_class("dim-label")
        box.append(hint)
        button = Gtk.Button(label="退出")
        button.set_halign(Gtk.Align.END)
        button.connect("clicked", lambda _b: self.quit())
        box.append(button)
        window.set_child(box)
        window.present()

    def _apply_pending_restore(self) -> None:
        request = backup.read_restore_request(cfg.config_path())
        if request is None:
            return
        try:
            backup.verify_backup(request)
            backup.create_backup(Path.home() / "category-backups")
            backup.restore_backup(request)
        except Exception as exc:
            backup.clear_restore_request(cfg.config_path())
            raise RuntimeError(f"恢复备份失败：{exc}") from exc
        backup.clear_restore_request(cfg.config_path())
        service.clear_graph_directory_cache()

    def do_activate(self) -> None:
        if self._startup_failed:
            return
        if "--selftest" not in sys.argv:
            try:
                self._apply_pending_restore()
            except Exception as exc:
                self._startup_failed = True
                self._show_startup_error(
                    str(exc),
                    hint="恢复请求已清除；请检查备份目录后重新请求恢复。",
                )
                return
        try:
            with db.connect() as conn:
                apply_migrations(conn)
        except Exception as exc:
            self._startup_failed = True
            self._show_startup_error(f"数据库初始化失败：{exc}")
            return
        if self.window is None:
            self.window = Window(self)
        self.window.load_plugins()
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
        if time.monotonic() < self.window.semantic_state.backoff_until:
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

def main() -> int:
    diagnostics.configure_logging()
    diagnostics.logger.info("category starting")
    service.ensure_managed_dirs()
    app = App()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
