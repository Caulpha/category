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
import tempfile
import threading
import time
import weakref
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
from .import_ui import ImportMixin  # noqa: E402
from . import actions, backup, db, history, notes, openers, operations, search_results, semantic, service  # noqa: E402
from . import notes_plugin  # noqa: E402
from .command_palette import CommandPalette  # noqa: E402
from .commands import Command, CommandRegistry  # noqa: E402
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
from .plugin_api import PageContext, PageSpec, PluginManager  # noqa: E402
from .settings_page import SettingsPageMixin  # noqa: E402

GLib.set_prgname("category")

APP_ID = os.environ.get("CATEGORY_GUI_APP_ID", "local.category.dev")


class WindowHost:
    """Narrow adapter exposed to plugins instead of the GTK window.

    Keep this class boring: every method here is part of the plugin contract,
    and changing it needs a compatibility story.
    """

    def __init__(self, window: Window) -> None:
        self._window = window

    def open_file(self, file_id: int, *, new_tab: bool = True) -> None:
        if new_tab:
            self._window._open_file_new_tab(int(file_id))
        else:
            self._window._open_file(int(file_id))

    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None:
        if new_tab:
            self._window._open_tag_new_tab(int(tag_id))
        else:
            self._window._open_tag(int(tag_id))

    def open_editor(self, path: str) -> None:
        self._window._open_editor(path)

    def open_multae(self, path: str) -> None:
        self._window._open_multae(path)

    def open_page(self, page_id: str) -> None:
        self._window._open_plugin_page(page_id)

    def list_tags(self) -> list[dict[str, object]]:
        with db.connect() as conn:
            return service.list_tags(conn)

    def list_files(self) -> list[dict[str, object]]:
        with db.connect() as conn:
            return service.list_files(conn)

    def plugin_settings(self, name: str) -> dict[str, object]:
        return self._window.config.plugin_settings(str(name))

    def update_plugin_settings(self, name: str, values: dict[str, object]) -> None:
        self._window.config.update_plugin_settings(str(name), dict(values))
        self._window._refresh_multae_plugin_actions()

    def create_multae_note(
        self,
        path: str,
        *,
        copy_tags: bool = True,
        copy_edges: bool = True,
        tag_id: int | None = None,
        file_id: int | None = None,
    ) -> str:
        if file_id is None:
            file_id = self._window.file_id_for_path(Path(path))
        target = notes.create_note(
            path,
            file_id=file_id,
            copy_tags=copy_tags,
            copy_edges=copy_edges,
            tag_id=tag_id,
        )
        self._window._open_multae(target)
        return str(target)

    def refresh(self) -> None:
        self._window._refresh_current_tab()

    def notify(self, message: str) -> None:
        self._window.status.set_text(str(message))


class Window(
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
        self.set_default_size(1100, 700)
        self.set_size_request(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.config = cfg.Config()
        self.history = history.HistoryStore()
        self.workspace = WorkspaceState(
            current_dir=service.MANAGED_ROOT,
            expanded={str(service.MANAGED_ROOT.resolve())},
            section_open={"real": True, "virtual": True, "graph": True},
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
    def _shortcut_matches(self, action: str, keyval: int, state: int) -> bool:
        shortcuts = self.config.data.get("shortcuts", {})
        raw = shortcuts.get(action) if isinstance(shortcuts, dict) else None
        if not isinstance(raw, str) or not raw.strip():
            return False
        valid, key, mods = Gtk.accelerator_parse(raw.strip())
        if not valid or key == 0:
            return False
        return key == keyval and mods == (state & Gtk.accelerator_get_default_mod_mask())

    def _register_commands(self) -> None:
        self._commands.add(
            Command(
                "command_palette",
                "打开命令面板",
                self._toggle_command_palette,
                "command_palette",
                "搜索并执行应用命令",
            )
        )
        self._commands.add(
            Command(
                "font_increase",
                "增大字体",
                lambda: self._adjust_font_size(1),
                None,
                "快捷键 Ctrl++ / Ctrl+=",
            )
        )
        self._commands.add(
            Command(
                "font_decrease",
                "缩小字体",
                lambda: self._adjust_font_size(-1),
                None,
                "快捷键 Ctrl+-",
            )
        )
        self._commands.add(
            Command(
                "refresh_page",
                "刷新当前标签页",
                self._refresh_current_tab,
                "refresh_page",
                "重新读取当前页面",
            )
        )
        self._commands.add(
            Command(
                "toggle_editor",
                "收起/展开编辑页",
                self._toggle_current_editor,
                "toggle_editor",
                "切换当前文档的编辑区",
            )
        )
        self._commands.add(
            Command(
                "toggle_preview",
                "收起/展开预览",
                self._toggle_current_preview,
                "toggle_preview",
                "切换当前文档的预览区",
            )
        )
        self._commands.add(Command("save_current", "保存当前文档", self._save_current, detail="保存当前编辑器或 .multae"))
        self._commands.add(Command("new_file", "新建文件", self._new_file, detail="在当前目录创建文件"))
        self._commands.add(Command("add_file", "加入文件…", self._add_file_from_disk, detail="复制到默认文件库并登记"))
        self._commands.add(Command("new_dir", "新建目录", self._new_dir, detail="在当前目录创建目录"))
        self._commands.add(Command("import_file", "导入文件…", self._import_dialog, detail="PDF 等文档"))
        self._commands.add(Command("open_settings", "打开设置", self._settings, detail="应用设置"))
        self._commands.add(Command("restore_graph_roots", "恢复已隐藏的图目录根", self._restore_graph_roots, detail="图目录"))
        self._commands.add(Command("focus_search", "聚焦搜索", self._focus_search, detail="切换到搜索页"))
        self._commands.add(Command("toggle_left", "收起/展开左栏", self._toggle_left, "toggle_left", "目录侧栏"))
        self._commands.add(Command("toggle_right", "收起/展开右栏", self._toggle_right_command, "toggle_right", "详情侧栏"))

    def load_plugins(self) -> None:
        """Activate installed plugins once, after the window exists."""
        if self._plugins_loaded:
            return
        self._plugins_loaded = True
        loaded, failures = self._plugin_manager.load(
            WindowHost(self), builtins=[notes_plugin]
        )
        for spec in self._plugin_manager.pages.all():
            command_id = f"plugin_page:{spec.ident}"
            if self._commands.get(command_id) is None:
                self._commands.add(
                    Command(
                        command_id,
                        f"打开插件页面：{spec.title}",
                        lambda sid=spec.ident: self._open_plugin_page(sid),
                        detail="插件页面",
                    )
                )
        if failures:
            detail = "；".join(f"{item.name}: {item.error}" for item in failures)
            self.status.set_text(f"插件加载失败（{len(failures)}）：{detail}")
        elif loaded:
            self.status.set_text(f"已加载 {len(loaded)} 个插件")
        self.refresh_plugin_pages()

    def _build_plugin_page(
        self, page_id: str
    ) -> tuple[PageSpec, Gtk.Widget, Callable[[], Gtk.Widget] | None] | None:
        spec = self._plugin_manager.pages.get(str(page_id))
        if spec is None:
            self.status.set_text(f"插件页面不存在：{page_id}")
            return None
        try:
            result = spec.factory(PageContext(spec.plugin_name, WindowHost(self)))
        except Exception as exc:
            self._error(f"打开插件页面失败：{exc}")
            return None
        side = None
        page = result
        if isinstance(result, tuple) and len(result) == 2:
            page, side = result
        if not isinstance(page, Gtk.Widget):
            self._error("插件页面工厂必须返回 Gtk.Widget 或 (Gtk.Widget, side_factory)")
            return None
        return spec, page, side

    def _plugin_refresh(self, page_id: str):
        return lambda: self._refresh_plugin_page(page_id)

    def _open_plugin_page(self, page_id: str) -> bool:
        built = self._build_plugin_page(page_id)
        if built is None:
            return False
        spec, page, side = built
        self._new_tab(
            spec.title,
            f"plugin:{spec.ident}",
            page,
            side=side,
            on_refresh=self._plugin_refresh(spec.ident),
            on_close=spec.on_close,
            plugin_page=spec.ident,
        )
        return True

    def _refresh_plugin_page(self, page_id: str) -> bool:
        built = self._build_plugin_page(page_id)
        if built is None:
            return False
        spec, page, side = built
        self._replace_current(
            spec.title,
            f"plugin:{spec.ident}",
            page,
            record=False,
            side=side,
            on_refresh=self._plugin_refresh(spec.ident),
            on_close=spec.on_close,
            plugin_page=spec.ident,
        )
        self.status.set_text("已刷新插件页面")
        return True

    def _execute_command(self, ident: str) -> bool:
        command = self._commands.get(ident)
        if command is None:
            return False
        if not command.is_enabled():
            self.status.set_text(f"命令不可用：{command.title}")
            return True
        command.run()
        return True

    def _toggle_command_palette(self) -> None:
        if self._command_palette is not None:
            palette = self._command_palette
            self._command_palette = None
            palette.destroy()
            return
        shortcuts = self.config.data.get("shortcuts", {})
        palette = CommandPalette(
            self,
            [command for command in self._commands.all() if command.is_enabled()],
            shortcuts if isinstance(shortcuts, dict) else {},
        )
        self._command_palette = palette
        palette.connect(
            "destroy",
            lambda p: setattr(self, "_command_palette", None)
            if self._command_palette is p
            else None,
        )
        palette.present()

    def _toggle_current_editor(self) -> None:
        tab = self.workspace.current()
        if tab is None:
            self.status.set_text("当前没有可折叠的编辑页")
            return
        editor = tab.get("editor")
        if editor is not None:
            editor._toggle_source()
        elif tab.get("multae") is not None:
            tab["multae"]._toggle_editor_expanded()
        else:
            self.status.set_text("当前标签页没有可折叠的编辑页")

    def _toggle_current_preview(self) -> None:
        tab = self.workspace.current()
        if tab is None:
            self.status.set_text("当前没有可折叠的预览页")
            return
        editor = tab.get("editor")
        if editor is not None:
            editor._toggle_preview()
            return
        multae_view = tab.get("multae")
        if multae_view is not None:
            if getattr(multae_view, "_view_mode", "") == "tree":
                self.status.set_text("Tree 模式没有可收起的预览")
                return
            multae_view._toggle_preview_expanded()
            return
        self.status.set_text("当前标签页没有可折叠的预览页")

    def _save_current(self) -> None:
        tab = self.workspace.current()
        if tab is None:
            self.status.set_text("当前没有可保存的文档")
            return
        editor = tab.get("editor")
        if editor is not None:
            editor.save()
            return
        multae_view = tab.get("multae")
        if multae_view is not None:
            multae_view._save_text()
            return
        self.status.set_text("当前标签页没有可保存的文档")

    def _focus_search(self) -> None:
        self._switch_left("search")
        self.search_entry.grab_focus()

    def _toggle_right_command(self) -> None:
        self.btn_right.set_active(not self.btn_right.get_active())

    def _apply_font_size(self) -> None:
        provider = getattr(self, "_font_provider", None)
        if provider is None:
            return
        provider.load_from_string(f"* {{ font-size: {self.config.font_size}pt; }}")
        self._sync_preview_font_size()

    def _sync_preview_font_size(self) -> None:
        """Keep rendered Markdown previews in step with the UI setting."""
        size = self.config.font_size
        for tab in getattr(self, "tabs", ()):
            for key in ("multae", "editor"):
                view = tab.get(key)
                apply_size = getattr(view, "apply_preview_font_size", None)
                if callable(apply_size):
                    try:
                        apply_size(size)
                    except Exception:
                        pass
        alive: list[weakref.ReferenceType[Any]] = []
        for ref in getattr(self, "_tag_note_editors", ()):
            widget = ref()
            if widget is None:
                continue
            alive.append(ref)
            apply_size = getattr(widget, "apply_preview_font_size", None)
            if callable(apply_size):
                try:
                    apply_size(size)
                except Exception:
                    pass
        self._tag_note_editors = alive

    def _adjust_font_size(self, delta: int) -> None:
        current = self.config.font_size
        size = max(cfg.FONT_SIZE_MIN, min(cfg.FONT_SIZE_MAX, current + delta))
        if size == current:
            self.status.set_text(f"字体大小已到边界：{size}")
            return
        self.config.font_size = size
        self._apply_font_size()
        try:
            self.config.save()
        except Exception as exc:
            self.status.set_text(f"字体已调整，但保存配置失败：{exc}")
            return
        self.status.set_text(f"字体大小：{size}")

    def _on_app_shortcut(self, _controller, keyval: int, _keycode: int, state: int) -> bool:
        if keyval == Gdk.KEY_Escape and self.result_batch.mode:
            self._exit_result_batch_mode()
            return True
        if keyval == Gdk.KEY_Escape and self.tree_batch.mode:
            self._exit_tree_batch_mode()
            return True
        if state & Gdk.ModifierType.CONTROL_MASK:
            if keyval in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
                self._adjust_font_size(1)
                return True
            if keyval in (Gdk.KEY_minus, Gdk.KEY_underscore, Gdk.KEY_KP_Subtract):
                self._adjust_font_size(-1)
                return True
        for command in self._commands.with_shortcuts():
            if command.shortcut_key and self._shortcut_matches(command.shortcut_key, keyval, state):
                self._execute_command(command.ident)
                return True
        return False

    def _run_shortcut(self, action: str) -> None:
        """Compatibility wrapper for callers that still use action ids."""
        self._execute_command(action)

    # -- 标题栏 -------------------------------------------------------
    def _section_row(self, text: str, depth: int, key: str | None = None, on_add=None, on_new=None) -> None:
        ident = f"section:{key or text}"
        fingerprint = (
            text,
            depth,
            key,
            self.workspace.section_open.get(key, True) if key else None,
            on_new is not None,
            on_add is not None,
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

        widget = TagNoteEditor(
            text,
            submit,
            self.file_refs_for_text,
            lambda file_id: self._open_file(file_id),
            font_size=self.config.font_size,
        )
        self._tag_note_editors.append(weakref.ref(widget))
        return widget

    def _tabs_referencing(self, kind: str, entity_id: int) -> int:
        count = 0
        for tab in self.workspace.tabs:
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
            for tab in self.workspace.tabs:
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
        tab = self.workspace.current()
        if tab is None:
            return
        if not (0 <= tab["hindex"] < len(tab["history"])):
            return
        spec = tab["history"][tab["hindex"]]
        title, page, side = self._spec_page(spec)
        side = self._reuse_side(side)
        key = f"{spec.get('kind')}:{spec.get('id', spec.get('path', ''))}"
        self._replace_current(
            title,
            key,
            page,
            record=False,
            side=side,
            on_refresh=self._refresh_spec_tab,
        )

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
                new_path = operations.rename_file_on_disk(file_id, name)
            except Exception as exc:
                self._error(f"重命名失败：{exc}")
                return
            self.status.set_text(f"文件已重命名为「{name}」")
            self._refresh_tab_titles()
            self._sync_open_multae_paths(file_id, new_path)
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

    def _sync_open_multae_paths(self, file_id: int, path: Path) -> None:
        for tab in list(self.workspace.tabs):
            page = tab.get("multae")
            if page is None or page.session.file_id != int(file_id):
                continue
            page.set_document_path(path)
            self._set_multae_tab_path(page, path)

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
                operations.rename_tag(tag_id, name)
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
            operations.update_tag_info(tag_id, info or None)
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

    def _detail_section_head(
        self,
        title: str,
        count: int,
        *,
        on_add: Callable[[], None] | None = None,
        add_tooltip: str = "添加",
    ) -> Gtk.Box:
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        head.append(self._section_label(f"{title}（{count}）"))
        if on_add is not None:
            add = Gtk.Button(icon_name="list-add-symbolic")
            add.add_css_class("flat")
            add.set_tooltip_text(add_tooltip)
            add.connect("clicked", lambda _b: on_add())
            head.append(add)
        return head

    def _attach_detail_menu(
        self, widget: Gtk.Widget, items: list[tuple[str, Callable[[], Any]]]
    ) -> None:
        gesture = Gtk.GestureClick()
        gesture.set_button(3)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect(
            "pressed",
            lambda _g, _n, _x, _y: self._show_detail_menu(widget, items),
        )
        widget.add_controller(gesture)

    def _show_detail_menu(
        self, anchor: Gtk.Widget, items: list[tuple[str, Callable[[], Any]]]
    ) -> None:
        old = getattr(self, "_detail_popover", None)
        if old is not None:
            old.popdown()
        pop = Gtk.Popover()
        pop.add_css_class("app-menu")
        pop.set_has_arrow(False)
        pop.set_parent(anchor)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)
        for label, handler in items:
            button = Gtk.Button(label=label)
            button.add_css_class("flat")
            button.set_halign(Gtk.Align.FILL)
            button.connect(
                "clicked",
                lambda _b, h=handler, p=pop: (p.popdown(), h()),
            )
            box.append(button)
        pop.set_child(box)

        def closed(_pop: Gtk.Popover) -> None:
            if getattr(self, "_detail_popover", None) is pop:
                self._detail_popover = None
            pop.unparent()

        pop.connect("closed", closed)
        pop.popup()
        self._detail_popover = pop

    def _confirm_delete_relation(
        self, kind: str, src: int, dst: int, rel: int, rel_name: str
    ) -> None:
        operation = (
            operations.remove_file_relation if kind == "file"
            else operations.remove_tag_relation
        )
        self._confirm(
            "删除关系",
            f"删除关系「{rel_name}」？",
            lambda: self._run_operation(
                lambda: operation(int(src), int(dst), int(rel)),
                success=f"已删除关系：{rel_name}",
            ),
        )

    def _relation_type_section(
        self,
        box: Gtk.Box,
        title: str,
        edges: list[dict[str, Any]],
        kind: str,
        *,
        rel_name: str,
        rel_id: int | None = None,
        on_add: Callable[[], None] | None = None,
    ) -> None:
        box.append(
            self._detail_section_head(
                title, len(edges), on_add=on_add, add_tooltip=f"添加{title}关系"
            )
        )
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
            dst = int(edge["dst_id"])
            if kind == "file":
                open_target = lambda o=dst: self._open_file(o)
            else:
                open_target = lambda o=dst: self._open_tag(o)
            btn.connect("clicked", lambda _b, action=open_target: action())
            if rel_id is not None:
                self._attach_detail_menu(
                    btn,
                    [
                        ("打开目标", open_target),
                        (
                            "删除关系",
                            lambda e=edge: self._confirm_delete_relation(
                                kind,
                                int(e["src_id"]),
                                int(e["dst_id"]),
                                int(rel_id),
                                rel_name,
                            ),
                        ),
                    ],
                )
            box.append(btn)

    def _open_tag(self, tag_id: int) -> None:
        self._navigate_to({"kind": "tag", "id": tag_id}, new_tab=False)

    def _open_editor(self, path: Path | str) -> None:
        target = str(Path(path).expanduser().resolve(strict=False))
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
        on_add: Callable[[], None] | None = None,
    ) -> None:
        box.append(
            self._detail_section_head(
                title, len(edges), on_add=on_add, add_tooltip=f"添加{title}关系"
            )
        )
        if not edges:
            box.append(self._dim("没有"))
            return
        for edge in edges:
            other = int(edge["other_id"])
            if outgoing:
                src_name, dst_name = self_name, edge["other_name"]
                src_self, dst_self = True, other == self_id
                src_id, dst_id = self_id, other
            else:
                src_name, dst_name = edge["other_name"], self_name
                src_self, dst_self = other == self_id, True
                src_id, dst_id = other, self_id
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
                open_target = lambda o=other: self._open_file(o)
            else:
                open_target = lambda o=other: self._open_tag(o)
            btn.connect("clicked", lambda _b, action=open_target: action())
            self._attach_detail_menu(
                btn,
                [
                    ("打开目标", open_target),
                    (
                        "删除关系",
                        lambda e=edge,
                        s=src_id,
                        d=dst_id: self._confirm_delete_relation(
                            kind, s, d, int(e["rel"]), str(e["rel_name"])
                        ),
                    ),
                ],
            )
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


class App(Gtk.Application):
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
        with tempfile.TemporaryDirectory() as opener_tmp:
            test_config = cfg.Config(Path(opener_tmp) / "config.json")
            assert test_config.opener_for("text/markdown", ".md") is None
            test_config.set_opener("md", "code")
            assert (test_config.opener_for("text/markdown", ".md") or {}).get("command") == "code"
            test_config.remove_opener("md")
            test_config.add_opener("md", "true")
            test_config.add_opener("md", "false")
            assert [x["command"] for x in test_config.openers_for("text/markdown", ".md")] == ["true", "false"]
            test_config.move_opener(0, 1)
            assert [x["command"] for x in test_config.openers_for("text/markdown", ".md")] == ["false", "true"]
            indices = [i for i, x in enumerate(test_config.data["openers"]) if x["mime"] == "md"]
            assert w._reorder_opener_drop(test_config, "md", indices[1], indices[0], False)
            assert [x["command"] for x in test_config.openers_for("text/markdown", ".md")] == ["true", "false"]
            test_config.add_opener_group("empty-test")
            assert "empty-test" in test_config.opener_keys()
            test_config.remove_opener("md")
            assert "md" in test_config.opener_keys()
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
        merged_tags = search_results.merge_tag_entries(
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
        merged_files = search_results.merge_file_entries(
            [{"file_id": 2, "original_name": "a.md", "rel_path": "a.md"}],
            [{"id": 2, "text": "a.md", "score": 0.5}],
        )
        assert len(merged_files) == 1, "同一文件应合并为一条结果"
        assert merged_files[2]["badges"] == ["匹配", "语义匹配 50.0%"], merged_files[2]["badges"]
        sample_basic = {
            "files": [
                {"file_id": 1, "original_name": "a.md", "rel_path": "a.md"},
                {"file_id": 2, "original_name": "b.md", "rel_path": "b.md"},
            ],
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
        def find_buttons(widget):
            found = []
            child = widget.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.Button):
                    found.append(child)
                found.extend(find_buttons(child))
                child = child.get_next_sibling()
            return found

        assert w._batch_items["files"][0][0] == 1, "搜索结果应记录批量文件项"
        batch_labels = [
            button.get_label()
            for button in find_buttons(w.stack.get_visible_child())
            if button.get_label()
        ]
        assert w._result_batch_bar.toggle.get_label() == "批量删除", "搜索结果应提供批量删除入口"
        assert w._result_batch_bar.actions["relations"].get_label() == "删除关系", "搜索结果应提供批量删除关系"
        assert w._result_batch_bar.actions["files"].get_label() == "删除文件", "搜索结果应提供批量删除文件"
        assert w._result_batch_bar.actions["tags"].get_label() == "删除标签", "搜索结果应提供批量删除标签"
        assert w._result_batch_bar.toggle.get_visible(), "批量删除入口初始应显示"
        assert not w._result_batch_bar.actions["files"].get_visible(), "批量操作初始应隐藏"
        w._enter_result_batch_mode()
        assert w.result_batch.mode, "没有进入搜索结果批量删除模式"
        assert w._result_batch_bar.actions["files"].get_visible(), "进入后应显示批量操作"
        assert w._result_batch_bar.select_all.get_visible(), "批量模式应显示全选按钮"
        assert w._result_batch_bar.select_all.get_label() == "全选"
        w._result_batch_bar.select_all.emit("clicked")
        assert set(w.result_batch.order) == w.result_batch.selected, "全选没有选中全部结果"
        assert w._result_batch_bar.select_all.get_label() == "取消全选"
        assert w._result_batch_bar.actions["files"].get_sensitive()
        w._result_batch_bar.select_all.emit("clicked")
        assert not w.result_batch.selected, "取消全选没有清空选择"
        assert w._result_batch_bar.select_all.get_label() == "全选"
        assert not w._result_batch_bar.actions["files"].get_sensitive()
        file_key = next(iter(w._result_chip_buttons))
        file_button = w._result_chip_buttons[file_key]
        file_button.emit("clicked")
        assert file_key in w.result_batch.selected, "点击结果条目没有选中"
        assert file_button.has_css_class("batch-selected"), "选中的结果条目没有高亮"
        assert w._result_batch_bar.actions["files"].get_label() == "删除文件 (1)"
        assert w._result_batch_bar.actions["tags"].get_sensitive() is False
        assert len(w.result_batch.order) >= 2, "拖动范围需要至少两个结果"
        w._batch_drag_anchor = w.result_batch.order[0]
        w._batch_drag_base = set()
        w._apply_batch_range("result", w.result_batch.order[1])
        assert w.result_batch.order[0] in w.result_batch.selected
        assert w.result_batch.order[1] in w.result_batch.selected, "拖动范围没有选中相邻结果"
        assert w._on_app_shortcut(w._shortcut_controller, Gdk.KEY_Escape, 0, 0)
        assert not w.result_batch.mode, "Esc 没有退出搜索结果批量删除模式"
        assert not w.result_batch.selected, "退出后搜索结果选择未清空"
        assert not file_button.has_css_class("batch-selected"), "退出后高亮未清除"
        assert w._result_batch_bar.toggle.get_visible(), "退出后批量删除入口未恢复"

        old_lookup = w._search_file_entry
        w._search_file_entry = lambda file_id, name: {
            "file_id": int(file_id),
            "name": name,
            "path": "/tmp/a.md",
            "registered": True,
        }
        menu_anchor = w.stack.get_visible_child()
        try:
            w._show_result_menu(menu_anchor, "file", 1, "a.md")
            pop = w._search_result_popover
            assert pop is not None
            menu_labels = [
                button.get_label()
                for button in find_buttons(pop.get_child())
                if button.get_label()
            ]
            for label in ("复制 ID", "复制路径", "重命名…", "删除文件…", "查看内容页"):
                assert label in menu_labels, f"文件右键菜单缺少：{label}"
        finally:
            if w._search_result_popover is not None:
                w._forget_search_result_popover(w._search_result_popover)
            w._search_file_entry = old_lookup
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
            (r for r in w.workspace.rows if getattr(r, "entry", None) and not r.entry["is_dir"]),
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
        assert w.search.nodes, "搜索树没有节点"
        search_tabs = [t for t in w.tabs if t.get("search")]
        assert len(search_tabs) == 1, "搜索结果应占用一个标签页"
        w.search_entry.set_text("y")
        w._do_search()
        assert len([t for t in w.tabs if t.get("search")]) == 1, "重复搜索应复用结果标签页"
        assert w.tabs[w.current_tab]["title"].endswith("y")
        assert callable(w.tabs[w.current_tab]["on_refresh"]), "搜索页应注册刷新回调"
        w._refresh_current_tab()
        assert w.tabs[w.current_tab]["key"] == "search", "搜索页刷新后不应丢失"
        assert len([t for t in w.tabs if t.get("search")]) == 1, "刷新搜索页不应重复开标签"
        node = w.search.nodes[0]
        w._add_child_node(node)
        assert node["children"]
        w._fork_node(node)
        assert len(w.search.nodes) >= 2
        child = node["children"][0]
        child["_results"] = {"basic": [], "related": []}
        w._invalidate_search_cache()
        assert "_results" not in child
        w.search.assemble()
        w._save_search_tree()
        assert "parent_node" not in Path(w.config.path).read_text(), "搜索树不应写入 UI 父引用"
        w._load_node(child)
        w.search_entry.set_text("y")
        w._do_search()
        assert w.search.current is child
        assert child.get("parent_node") is node
        assert child.get("_results") is not None
        assert w.config.data["search_trees"], "搜索树没有写入配置"
        w.btn_dir.set_active(True)
        assert w._similar_tags("不存在的名字") == []
        w.btn_plugin.set_active(True)
        assert w.left_stack.get_visible_child_name() == "plugin"
        w.btn_dir.set_active(True)
        w._open_tag(1)
        assert not w.tabs[w.current_tab].get("search"), "从搜索页跳到实体后应清除搜索标记"
        w._open_tag(2)
        assert w.btn_refresh.get_sensitive(), "刷新按钮应可用"
        assert callable(w.tabs[w.current_tab].get("on_refresh")), "实体页应注册刷新回调"
        from .page_side import PageSide
        w._refresh_current_tab()
        assert w.btn_refresh.get_sensitive(), "刷新后刷新按钮应仍可用"
        assert w.tabs[w.current_tab]["key"].startswith("tag:"), "实体页刷新后身份应保持"
        first_chip = w.tabbar.get_first_child()
        assert first_chip is not None and first_chip.has_css_class("tab-chip")
        updated_details = []
        old_side = PageSide(
            "selftest",
            lambda: Gtk.Box(),
            lambda widget: updated_details.append(widget),
        )
        w.tabs[w.current_tab]["side"] = old_side
        w._set_right_mode("detail")
        first_detail = w.right_detail.get_first_child()
        assert first_detail is not None, "标签页详情为空"
        updated_details.clear()
        w._refresh_tabbar()
        assert w.right_detail.get_first_child() is first_detail, "同一详情被重复重建"
        assert updated_details == [first_detail], "同一详情应原地更新"
        replacement = PageSide("selftest", lambda: Gtk.Box(), lambda widget: None)
        assert w._reuse_side(replacement) is old_side, "同一实体刷新应复用旧详情对象"
        w.tabs[w.current_tab]["side"] = PageSide("selftest2", lambda: Gtk.Box())
        w._refresh_tabbar()
        refreshed_detail = w.right_detail.get_first_child()
        assert refreshed_detail is not None and refreshed_detail is not first_detail, "侧栏对象变化应重建详情"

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
        w.graph_view.set_context("file", 1)
        assert w.graph_view._mode_grid.get_visible(), "文件 graph 应显示视图切换"
        assert w.graph_view._mode_buttons["out"].get_label() == "作为源"
        assert w.graph_view._mode_buttons["in"].get_label() == "作为靶"
        assert w.graph_view._mode_buttons["both"].get_label() == "混合"
        assert not w.graph_view._mode_buttons["relation"].get_visible(), (
            "文件 graph 不应显示关系实例视图"
        )
        assert w.graph_view._file_mode == "both"
        w.graph_view._mode_buttons["out"].set_active(True)
        assert w.graph_view._file_mode == "out", "文件 graph 没有切换到作为源"
        w.graph_view._mode_buttons["in"].set_active(True)
        assert w.graph_view._file_mode == "in", "文件 graph 没有切换到作为靶"
        w.graph_view._mode_buttons["both"].set_active(True)
        doomed = w.search.new_node("selftest-doom")
        w.search.nodes.append(doomed)
        w._delete_search_node(doomed)
        assert doomed not in w.search.nodes, "搜索节点未删除"
        parent = w.search.new_node("selftest-parent")
        child = w.search.new_node("selftest-child")
        parent["children"] = [child]
        sibling = w.search.new_node("selftest-sibling")
        w.search.nodes.extend([parent, sibling])
        w.search.assemble()
        assert w.tree_bulk_button.get_sensitive(), "搜索树批量删除按钮应可用"
        w._enter_tree_batch_mode()
        assert w.tree_batch.mode, "没有进入搜索树批量删除模式"
        assert w.tree_batch_exit.get_visible(), "批量删除退出按钮没有显示"
        assert w.tree_select_all.get_visible(), "搜索树批量模式应显示全选按钮"
        assert w.tree_select_all.get_label() == "全选"
        w.tree_select_all.emit("clicked")
        assert set(w.tree_batch.order) == w.tree_batch.selected, "搜索树全选没有选中全部节点"
        assert w.tree_select_all.get_label() == "取消全选"
        assert w.tree_bulk_button.get_label() == f"删除所选 ({len(w.tree_batch.order)})"
        w.tree_select_all.emit("clicked")
        assert not w.tree_batch.selected, "搜索树取消全选没有清空选择"
        assert w.tree_select_all.get_label() == "全选"
        assert not w.tree_bulk_button.get_sensitive()
        first_row = w.tree_box.get_first_child()
        assert first_row is not None, "批量模式没有渲染节点行"
        first_toggle = first_row.get_first_child()
        assert isinstance(first_toggle, Gtk.ToggleButton), "批量模式节点应可点击"
        first_toggle.set_active(True)
        assert len(w.tree_batch.selected) == 1, "点击节点没有选中"
        w._set_tree_batch_selected(child, True)
        w._set_tree_batch_selected(sibling, True)
        assert len(w.tree_batch.selected) == 3, "批量删除选择状态不正确"
        assert w.tree_bulk_button.get_label() == "删除所选 (3)", "批量删除按钮没有显示选择数"
        assert len(w.tree_batch.order) >= 2, "拖动范围需要至少两个搜索节点"
        w._batch_drag_anchor = w.tree_batch.order[-2]
        w._batch_drag_base = set()
        w._apply_batch_range("tree", w.tree_batch.order[-1])
        assert w.tree_batch.order[-2] in w.tree_batch.selected
        assert w.tree_batch.order[-1] in w.tree_batch.selected, "拖动范围没有选中相邻搜索节点"
        assert w._on_app_shortcut(w._shortcut_controller, Gdk.KEY_Escape, 0, 0)
        assert not w.tree_batch.mode, "Esc 没有退出搜索树批量删除模式"
        assert not w.tree_batch.selected, "退出批量删除后选择未清空"
        assert not w.tree_batch_exit.get_visible(), "退出后批量删除退出按钮仍显示"
        removed = w._delete_search_nodes([parent, child, sibling])
        assert removed == 3, "搜索树批量删除数量不正确"
        assert parent not in w.search.nodes and sibling not in w.search.nodes, "搜索树批量删除失败"
        assert not any(node is child for node in w.search.walk(w.search.nodes)), "子节点未随父节点删除"
        assert w.btn_back.get_sensitive(), "后退按钮应可用"
        w._go_history(-1)
        assert w.tabs[w.current_tab]["hindex"] == 0
        w._go_history(1)
        assert w.tabs[w.current_tab]["hindex"] == 1
        for n in range(20):
            w._open_tag(100 + n)
        assert len(w.tabs) <= 15, "标签页超过上限"
        # Keep this assertion independent of whether a local semantic model
        # happens to be cached on the machine running the self-test.
        w.config.data.setdefault("semantic", {})["enabled"] = False
        w._refresh_semantic_state()
        assert not w.semantic_star.get_sensitive()
        assert "不可用" in (w.semantic_star.get_tooltip_text() or "")
        w.config.data.setdefault("semantic", {})["enabled"] = True
        w.semantic_state.last_error = "语义搜索不可用：本地语义模型未缓存"
        w._refresh_semantic_state()
        assert not w.semantic_star.get_sensitive(), "语义模型加载失败后星标应置灰"
        assert "不可用" in (w.semantic_star.get_tooltip_text() or "")
        w.semantic_state.last_error = ""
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
        assert w.config.new_file_format == "md"
        assert w.config.font_size >= 8
        old_font = w.config.font_size
        w.config.font_size = cfg.FONT_SIZE_DEFAULT
        w._apply_font_size()
        w._adjust_font_size(1)
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT + 1
        w._adjust_font_size(-1)
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT
        w.config.font_size = cfg.FONT_SIZE_DEFAULT
        w._apply_font_size()
        assert w._on_app_shortcut(
            None, Gdk.KEY_plus, 0, Gdk.ModifierType.CONTROL_MASK
        ), "Ctrl++ 应调整字体"
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT + 1
        assert w._on_app_shortcut(
            None, Gdk.KEY_minus, 0, Gdk.ModifierType.CONTROL_MASK
        ), "Ctrl+- 应调整字体"
        assert w.config.font_size == cfg.FONT_SIZE_DEFAULT
        w.config.font_size = old_font
        w._apply_font_size()
        assert w._can_convert_to_multae(Path("note.md"), "text/markdown")
        assert not w._can_convert_to_multae(Path("photo.png"), "image/png")
        assert w._shortcut_matches(
            "toggle_editor", Gdk.KEY_e, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+E 应匹配展开编辑器"
        assert w._shortcut_matches(
            "toggle_preview", Gdk.KEY_q, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+Q 应匹配收起预览"
        assert w._shortcut_matches(
            "refresh_page", Gdk.KEY_r, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+R 应匹配刷新"
        assert w._shortcut_matches(
            "command_palette", Gdk.KEY_k, Gdk.ModifierType.CONTROL_MASK
        ), "默认 Ctrl+K 应匹配命令面板"
        assert {
            "command_palette",
            "refresh_page",
            "toggle_editor",
            "toggle_preview",
        } <= set(w._commands.ids())
        assert w.btn_commands is not None, "标题栏应有命令面板按钮"
        called = []
        probe_palette = CommandPalette(
            w,
            [Command("probe_command", "探针命令", lambda: called.append(True))],
            {},
        )
        probe_palette._refresh()
        assert len(probe_palette._rows) == 1
        probe_palette._run_first()
        assert called == [True], "命令面板没有执行命令"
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

        # Plugin pages use the same tab lifecycle as built-in pages.  Refresh
        # must rebuild in place and keep the page identity so the command
        # palette cannot accumulate duplicate tabs.
        w._plugin_manager.pages.add(
            PageSpec(
                "selftest.page",
                "selftest",
                "插件探针",
                lambda _ctx: Gtk.Label(label="plugin probe"),
            )
        )
        assert w._open_plugin_page("selftest.page"), "插件页面没有打开"
        plugin_tab = w.tabs[w.current_tab]
        assert plugin_tab["plugin_page"] == "selftest.page"
        assert callable(plugin_tab["on_refresh"]), "插件页面应注册刷新回调"
        assert w._refresh_current_tab() is None
        assert w.tabs[w.current_tab]["plugin_page"] == "selftest.page"
        assert w._refresh_plugin_page("selftest.page"), "插件页面刷新失败"
        assert w.tabs[w.current_tab]["plugin_page"] == "selftest.page"
        w._close_tab_now(w.current_tab)
        print("selftest ok")
        self.quit()
        return False


def main() -> int:
    service.ensure_managed_dirs()
    app = App()
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
