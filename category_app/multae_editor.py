"""Multae 编辑区、标题与预览面板的布局与状态控制。"""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
from gi.repository import Gdk, Gtk, GtkSource, Pango  # noqa: E402

from .editor_assist import EditorAssist  # noqa: E402
from .editor_input import insert_time_marker  # noqa: E402
from .editor_mask import MaskOverlay  # noqa: E402
from .multae_preview import MultaePreview  # noqa: E402
from .vim import VimEngine  # noqa: E402
from .vim_constants import INSERT  # noqa: E402
from . import diagnostics, theme


class MultaeEditorMixin:
    """Editor chrome and preview controls for :class:`MultaeView`."""

    def _build_editor_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        panel.add_css_class("multae-panel")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        head.add_css_class("multae-editor-head")
        self._editor_head = head
        self._title_entry = Gtk.Entry()
        self._title_entry.set_text(self.path.stem)
        self._title_entry.set_position(0)
        self._title_entry.set_placeholder_text("文档标题")
        self._title_entry.set_hexpand(True)
        self._title_entry.set_width_chars(10)
        self._title_entry.add_css_class("multae-title-entry")
        self._title_entry.set_tooltip_text(
            "编辑文档标题；按 Enter 或离开输入框后重命名 .multae 文件"
        )
        self._title_entry.connect("activate", self._commit_title)
        title_focus = Gtk.EventControllerFocus()
        title_focus.connect("leave", self._commit_title)
        self._title_entry.add_controller(title_focus)
        head.append(self._title_entry)
        suffix = Gtk.Label(label=self.path.suffix or ".multae", xalign=0)
        suffix.add_css_class("multae-title-suffix")
        head.append(suffix)
        panel.append(head)

        info = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._editor_info = info
        info.set_margin_start(10)
        info.set_margin_end(10)
        info.set_margin_bottom(4)
        self._format_label = Gtk.Label(xalign=1)
        self._format_label.add_css_class("multae-sub")
        self._format_label.set_halign(Gtk.Align.END)
        info.append(self._format_label)
        panel.append(info)

        buffer = GtkSource.Buffer()
        language = GtkSource.LanguageManager.get_default().get_language("markdown")
        if language is not None:
            buffer.set_language(language)
            buffer.set_highlight_syntax(True)
        self._recent_tag = buffer.create_tag("multae-recent")
        self._recent_tag.set_property("background", "rgba(126,190,255,0.30)")
        valid = buffer.create_tag("multae-token-valid")
        valid.set_property("foreground", "#176b32")
        valid.set_property("weight", Pango.Weight.BOLD)
        invalid = buffer.create_tag("multae-token-invalid")
        invalid.set_property("foreground", "#b3261e")
        invalid.set_property("weight", Pango.Weight.BOLD)
        try:
            invalid.set_property("underline", Pango.Underline.ERROR)
        except Exception:
            invalid.set_property("underline", Pango.Underline.SINGLE)

        view = GtkSource.View(buffer=buffer)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_show_line_numbers(True)
        view.set_left_margin(8)
        view.set_right_margin(12)
        view.set_top_margin(6)
        view.set_bottom_margin(8)
        view.set_hexpand(True)
        view.set_vexpand(True)
        view.set_has_tooltip(True)
        view.connect("query-tooltip", self._on_query_tooltip)
        self._text_view = view
        self._source_buffer = buffer
        self._apply_source_scheme()
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(view)
        scroller.set_vexpand(True)
        scroller.set_min_content_width(360)
        try:
            mask_color = self.app.config.mask_color
            mask_mode = self.app.config.mask_mode
            mask_window = self.app.config.mask_window
        except Exception:
            mask_color, mask_mode, mask_window = "#3f3f46", "center", 6
        self._mask_overlay = MaskOverlay(
            scroller,
            view,
            color=mask_color,
            mode=mask_mode,
            window=mask_window,
            enabled=self._mask_enabled,
        )
        panel.append(self._mask_overlay)

        buffer.connect("changed", self._on_body_changed)
        buffer.connect("notify::cursor-position", self._on_cursor_moved)
        buffer.connect("insert-text", self._on_insert_text)
        key = Gtk.EventControllerKey()
        key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key.connect("key-pressed", self._on_key)
        view.add_controller(key)
        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        target.connect("drop", self._on_drop_files)
        view.add_controller(target)
        if getattr(self.app.config, "vim_mode", False):
            self._vim = VimEngine(
                view,
                on_status=self._update_vim_status,
                on_save=self._save_text,
                on_quit=self._request_close,
                on_force_quit=self._force_close,
                on_reload=lambda force=False: self.reload_if_changed(force=force),
                clipboard=bool(getattr(self.app.config, "vim_clipboard", False)),
            )
            self._update_vim_status()
        self._assist = EditorAssist(
            view,
            buffer,
            lambda: self.app.config,
            typing_allowed=self._assist_typing_allowed,
        )
        return panel

    def _assist_typing_allowed(self) -> bool:
        vim = getattr(self, "_vim", None)
        return vim is None or vim.mode == INSERT

    def _insert_time_shortcut(self, keyval, state) -> bool:
        if self.read_only:
            return False
        matcher = getattr(getattr(self, "app", None), "_shortcut_matches", None)
        if not callable(matcher) or not matcher("insert_time", keyval, state):
            return False
        view = getattr(self, "_text_view", None)
        buffer = getattr(self, "_source_buffer", None)
        if view is None or buffer is None:
            return False
        try:
            if not view.get_editable() or not view.is_sensitive():
                return False
        except Exception:
            return False
        if not self._assist_typing_allowed():
            return False
        insert_time_marker(buffer)
        return True

    def apply_editor_assist_settings(self) -> None:
        assist = getattr(self, "_assist", None)
        if assist is not None:
            assist.apply_settings()


    def _reset_title_entry(self) -> None:
        if self._title_entry is not None:
            self._title_entry.set_text(self.path.stem)
            self._title_entry.set_position(0)


    def _title_error(self, message: str) -> None:
        self._reset_title_entry()
        self._set_status(message)


    def _commit_title(self, *_args) -> None:
        """Rename the .multae file when the inline title entry changes."""
        if self._renaming_title or self._title_entry is None:
            return
        raw = self._title_entry.get_text().strip()
        suffix = self.path.suffix or ".multae"
        if suffix and raw.endswith(suffix):
            raw = raw[: -len(suffix)].rstrip()
        if not raw:
            self._title_error("标题不能为空")
            return
        if raw in {".", ".."} or any(char in raw for char in ("/", "\\", "\x00")):
            self._title_error("标题不能包含路径分隔符")
            return
        if raw == self.path.stem:
            self._reset_title_entry()
            return
        old_path = self.path
        new_path = old_path.with_name(raw + suffix)
        if new_path.exists() and new_path != old_path:
            self._title_error(f"已存在同名文件：{new_path.name}")
            return
        if not old_path.exists():
            self._title_error(f"文件不存在：{old_path}")
            return
        self._renaming_title = True
        try:
            try:
                old_path.rename(new_path)
            except OSError as exc:
                self._title_error(f"重命名失败：{exc}")
                return
            if self.session.file_id is not None:
                try:
                    from . import operations

                    targets = self.app._registration_targets(new_path)
                    if targets:
                        root, rel_path = targets[0]
                        operations.move_file(
                            self.session.file_id,
                            new_name=new_path.name,
                            root_key=root,
                            rel_path=rel_path,
                        )
                except Exception as exc:
                    try:
                        new_path.rename(old_path)
                    except OSError:
                        pass
                    self._title_error(f"重命名失败：{exc}")
                    return
            self.path = new_path
            if self.on_path_changed is not None:
                self.on_path_changed(new_path)
            if self.on_title_changed is not None:
                self.on_title_changed(self.tab_title())
            self._reset_title_entry()
            self._set_status(f"已重命名为「{new_path.name}」")
        finally:
            self._renaming_title = False


    def _on_mask_toggled(self, button) -> None:
        self._mask_enabled = bool(button.get_active())
        if self._mask_overlay is not None:
            self._mask_overlay.set_enabled(self._mask_enabled)
        if self._mask_enabled and not self._editor_expanded:
            self._toggle_editor_expanded()

    def apply_mask_settings(self) -> None:
        """Pick up colour/mode/window changes without changing this tab's switch."""
        if self._mask_overlay is None:
            return
        try:
            self._mask_overlay.set_settings(
                color=self.app.config.mask_color,
                mode=self.app.config.mask_mode,
                window=self.app.config.mask_window,
            )
        except Exception as exc:
            diagnostics.report_exception(
                "MultaeEditorMixin.apply_mask_settings", exc, level="warning"
            )

    def _toggle_editor_expanded(self) -> None:
        """Show the editor beside the preview, or fold it away."""
        if getattr(self, "_view_mode", "") == "tree":
            if getattr(self, "_tree_edit", None) is not None:
                finish = getattr(self, "_finish_tree_block_edit", None)
                if finish is not None:
                    finish()
            return
        if self._paned is None or self._editor_panel is None:
            return
        expanded = not self._editor_expanded
        if not expanded:
            self._remember_split()
        if not expanded and not self._preview_expanded:
            self._preview_expanded = True
        self._editor_expanded = expanded
        self._apply_pane_state(focus_editor=expanded)


    def _toggle_preview_expanded(self) -> None:
        """Show the preview beside the editor, or fold it away."""
        if getattr(self, "_view_mode", "") == "tree":
            if getattr(self, "_tree_edit", None) is None:
                begin = getattr(self, "_begin_tree_block_edit", None)
                if begin is not None:
                    begin()
            return
        if self._paned is None or self._preview_panel is None:
            return
        expanded = not self._preview_expanded
        if not expanded:
            self._remember_split()
        focus_editor = False
        if not expanded and not self._editor_expanded:
            self._editor_expanded = True
            focus_editor = True
        self._preview_expanded = expanded
        self._apply_pane_state(focus_editor=focus_editor)


    def _remember_split(self) -> None:
        if self._paned is None or not self._editor_expanded or not self._preview_expanded:
            return
        position = self._paned.get_position()
        if position > 0:
            self._split_position = position


    def _apply_pane_state(self, *, focus_editor: bool = False) -> None:
        if (
            self._paned is None
            or self._editor_panel is None
            or self._preview_panel is None
        ):
            return
        if self._editor_expanded and self._preview_expanded:
            if self._split_position > 0:
                self._paned.set_position(self._split_position)
        self._editor_panel.set_visible(self._editor_expanded)
        self._preview_panel.set_visible(self._preview_expanded)
        if self._expand_button is not None:
            self._expand_button.set_label(
                "收起编辑" if self._editor_expanded else "展开编辑"
            )
            self._expand_button.set_tooltip_text(
                "隐藏正文编辑区" if self._editor_expanded else "显示正文编辑区"
            )
        if self._preview_button is not None:
            self._preview_button.set_label(
                "收起预览" if self._preview_expanded else "展开预览"
            )
            self._preview_button.set_tooltip_text(
                "隐藏预览区" if self._preview_expanded else "显示预览区"
            )
        if getattr(self.app.config, "vim_mode", False):
            self._vim_status.set_visible(self._editor_expanded)
        if focus_editor and self._text_view is not None:
            self._text_view.grab_focus()


    def _build_preview_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        panel.add_css_class("multae-panel")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.add_css_class("multae-editor-head")
        title = Gtk.Label(label="预览", xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        self._preview_hint = Gtk.Label(xalign=1)
        self._preview_hint.add_css_class("multae-sub")
        self._preview_hint.set_hexpand(True)
        head.append(self._preview_hint)
        panel.append(head)
        self._preview_container = Gtk.Overlay()
        self._preview_container.set_hexpand(True)
        self._preview_container.set_vexpand(True)
        base = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        base.set_hexpand(True)
        base.set_vexpand(True)
        self._preview_container.set_child(base)
        self._preview_controller = MultaePreview(
            self._preview_container,
            make_webview=self._make_preview,
            current_text=self._buffer_text,
            render_page=self._render_text,
            render_body=self._render_body_text,
            font_size=lambda: self.app.config.font_size,
            auto_preview=lambda: self._auto_preview,
            on_state_changed=self._update_preview_controls,
            on_ready=self._apply_pending_outline_jump,
        )
        self._preview_controller.attach()
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self._preview_container)
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        scroller.set_min_content_width(320)
        panel.append(scroller)
        return panel

    def _apply_source_scheme(self) -> None:
        """Match the Multae source view to the resolved light/dark theme."""
        buffer = getattr(self, "_source_buffer", None)
        manager = GtkSource.StyleSchemeManager.get_default()
        if buffer is None or manager is None:
            return
        app = getattr(self, "app", None)
        mode = getattr(app, "resolved_theme", theme.THEME_LIGHT)
        for name in theme.source_style_scheme_names(mode):
            scheme = manager.get_scheme(name)
            if scheme is not None:
                buffer.set_style_scheme(scheme)
                return

    def apply_preview_theme(self) -> None:
        """Reload source colours and preview so the page follows the theme."""
        self._apply_source_scheme()
        controller = self._preview_controller
        if controller is not None:
            controller.reload_page()

    def apply_preview_font_size(self, font_size: int | None = None) -> None:
        """Update the rendered Markdown without reloading the whole document."""
        if font_size is None:
            font_size = self.app.config.font_size
        if self._tree_view is not None:
            self._tree_view.set_font_size(font_size)
        if self._preview_controller is not None:
            self._preview_controller.apply_font_size(font_size)


    def _on_auto_preview_toggled(self, button) -> None:
        self._auto_preview = bool(button.get_active())
        try:
            config = self.app.config.data.setdefault("multae", {})
            config["auto_preview"] = self._auto_preview
            self.app.config.save()
        except Exception as exc:
            diagnostics.report_exception(
                "MultaeEditorMixin._on_auto_preview_toggled", exc, level="warning"
            )
        controller = self._preview_controller
        if controller is None:
            return
        if self._auto_preview:
            controller.refresh()
        else:
            controller.cancel()
            text = self._buffer_text() if self._source_buffer is not None else ""
            controller.set_stale(text != controller.text)


    def _update_preview_controls(self) -> None:
        stale = bool(self._preview_controller and self._preview_controller.stale)
        if self._refresh_button is not None:
            self._refresh_button.set_sensitive(stale)
            if stale:
                self._refresh_button.add_css_class("suggested-action")
            else:
                self._refresh_button.remove_css_class("suggested-action")
        if self._preview_hint is not None:
            self._preview_hint.set_text(
                "内容已变更，点击刷新" if stale else "已同步"
            )
