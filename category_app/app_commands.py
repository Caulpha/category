"""应用命令、快捷键、字体与标签页动作。"""

from __future__ import annotations

import weakref
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

from . import config as cfg  # noqa: E402
from .command_palette import CommandPalette  # noqa: E402
from .commands import Command  # noqa: E402
from .plugin_api import PageDocument, PageViewControls  # noqa: E402
from . import diagnostics


class CommandsMixin:
    """Command and shortcut actions for :class:`category_app.app.Window`."""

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
        self._commands.add(Command("add_graph_root", "添加图目录根…", self._add_graph_root, detail="图目录"))
        self._commands.add(Command("focus_search", "聚焦搜索", self._focus_search, detail="切换到搜索页"))
        self._commands.add(Command("toggle_left", "收起/展开左栏", self._toggle_left, "toggle_left", "目录侧栏"))
        self._commands.add(Command("toggle_right", "收起/展开右栏", self._toggle_right_command, "toggle_right", "详情侧栏"))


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
            return
        multae = tab.get("multae")
        if multae is not None:
            multae._toggle_editor_expanded()
            return
        page = tab.get("page")
        if isinstance(page, PageViewControls):
            if not page.toggle_editor():
                self.status.set_text("当前页面没有可折叠的编辑页")
            return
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
            multae_view._toggle_preview_expanded()
            return
        page = tab.get("page")
        if isinstance(page, PageViewControls):
            if not page.toggle_preview():
                self.status.set_text("当前页面没有可折叠的预览页")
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
        page = tab.get("page")
        if isinstance(page, PageDocument):
            page.save()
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
                    except Exception as exc:
                        diagnostics.report_exception(
                            "CommandsMixin._sync_preview_font_size", exc, level="debug"
                        )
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
                except Exception as exc:
                    diagnostics.report_exception(
                        "CommandsMixin._sync_preview_font_size", exc, level="debug"
                    )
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


    def _on_save_shortcut(self, _controller, keyval: int, _keycode: int, state: int) -> bool:
        """Save after the focused editor's input method has seen Ctrl+S.

        This handler is installed on the window in the bubble phase.  Editors
        let Ctrl+S pass through their capture controllers, so the input method
        receives a full combination rather than a lone Ctrl press and does not
        switch the input method.
        """

        if not (state & Gdk.ModifierType.CONTROL_MASK):
            return False
        if keyval not in (Gdk.KEY_s, Gdk.KEY_S):
            return False
        self._save_current()
        return True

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
