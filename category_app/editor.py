"""内置 Markdown 编辑器：GtkSourceView + WebKit 预览 + 小 Vim 层。"""

from __future__ import annotations

import os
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
gi.require_version("GtkSource", "5")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gio, GLib, Gtk, GtkSource, WebKit  # noqa: E402

from . import markdown_render, theme, vim  # noqa: E402
from .editor_assist import EditorAssist  # noqa: E402
from .editor_input import insert_time_marker  # noqa: E402
from .webview_lifecycle import dispose_webview  # noqa: E402
from . import diagnostics
from .editor_mask import MaskOverlay  # noqa: E402
from .special_tokens import CATEGORY_REF_RE, apply_token_tags  # noqa: E402

CSS = """
.editor-toolbar { background: alpha(currentColor, 0.04); border-bottom: 1px solid alpha(currentColor, 0.14); }
.editor-toolbar label { margin-top: 1px; }
.editor-status { padding: 3px 8px; border-top: 1px solid alpha(currentColor, 0.12); }
.editor-status label { font-size: 0.82em; }
.editor-command { padding: 4px 8px; border-top: 1px solid alpha(currentColor, 0.12); background: alpha(currentColor, 0.035); font-family: monospace; }
.draft-banner { background: #fff4c2; padding: 7px 10px; border-bottom: 1px solid #e6d59a; }
textview.editor-source { font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; }
"""


class CarpeEditor(Gtk.Box):
    def __init__(
        self,
        app: Any,
        path: Path,
        *,
        on_title_changed: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self.path = Path(path).expanduser().resolve(strict=False)
        self.on_title_changed = on_title_changed
        self._file_id: int | None = None
        try:
            self._file_id = app.file_id_for_path(self.path)
        except Exception:
            self._file_id = None
        self._loading = True
        self.dirty = False
        self._draft_timer: int | None = None
        self._preview_timer: int | None = None
        self._webview_cleaned = False
        self._split_position = 420
        try:
            self._mask_enabled = bool(app.config.mask_default_enabled)
        except Exception:
            self._mask_enabled = False
        self._saved_text = ""
        self._read_file()
        self._build()
        self._loading = False
        self._update_title()
        self._update_status()
        self._update_preview()

    # -- 文件 -------------------------------------------------------
    def _read_file(self) -> None:
        try:
            self._saved_text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._saved_text = ""
        except (OSError, UnicodeDecodeError) as exc:
            self._saved_text = ""
            self._read_error = str(exc)
        else:
            self._read_error = ""
        self._draft_text = ""
        self._draft_meta: dict[str, Any] | None = None
        try:
            loaded = self.app.history.load_draft(self.path)
        except Exception:
            loaded = None
        if loaded is not None:
            raw, meta = loaded
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("utf-8", "replace")
            if text != self._saved_text:
                self._draft_text = text
                self._draft_meta = meta

    # -- UI ---------------------------------------------------------
    def _build(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

        self.buffer = GtkSource.Buffer()
        manager = GtkSource.LanguageManager.get_default()
        language = manager.get_language("markdown") if manager else None
        if language is not None:
            self.buffer.set_language(language)
        self._apply_source_scheme()
        self.buffer.set_text(self._saved_text)
        self.buffer.set_modified(False)
        self._refresh_special_tokens()

        self.view = GtkSource.View(buffer=self.buffer)
        self.view.add_css_class("editor-source")
        self.view.set_monospace(True)
        self.view.set_show_line_numbers(True)
        self.view.set_highlight_current_line(True)
        self.view.set_auto_indent(True)
        self.view.set_indent_width(4)
        self.view.set_tab_width(4)
        self.view.set_insert_spaces_instead_of_tabs(True)
        self.view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.view.set_left_margin(8)
        self.view.set_right_margin(12)
        self.view.set_top_margin(6)
        self.view.set_bottom_margin(8)

        source_scroller = Gtk.ScrolledWindow()
        source_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        source_scroller.set_child(self.view)
        source_scroller.set_hexpand(True)
        source_scroller.set_vexpand(True)
        source_scroller.set_min_content_width(320)
        self.source_scroller = source_scroller
        try:
            mask_color = self.app.config.mask_color
            mask_mode = self.app.config.mask_mode
            mask_window = self.app.config.mask_window
        except Exception:
            mask_color, mask_mode, mask_window = "#3f3f46", "center", 6
        self.mask_overlay = MaskOverlay(
            source_scroller,
            self.view,
            color=mask_color,
            mode=mask_mode,
            window=mask_window,
            enabled=self._mask_enabled,
        )
        self.source_pane = self.mask_overlay

        self.preview = WebKit.WebView()
        self.preview.set_hexpand(True)
        self.preview.set_vexpand(True)
        content_manager = self.preview.get_user_content_manager()
        content_manager.register_script_message_handler("copyCode")
        content_manager.register_script_message_handler("openLink")
        content_manager.register_script_message_handler("openFile")
        content_manager.connect("script-message-received::copyCode", self._on_copy_code)
        content_manager.connect("script-message-received::openLink", self._on_open_link)
        content_manager.connect("script-message-received::openFile", self._on_open_file)
        self.preview.connect("decide-policy", self._on_decide_policy)
        self.preview.connect("map", self._on_preview_map)

        preview_scroller = Gtk.ScrolledWindow()
        preview_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        preview_scroller.set_child(self.preview)
        preview_scroller.set_hexpand(True)
        preview_scroller.set_vexpand(True)
        preview_scroller.set_min_content_width(280)
        self.preview_scroller = preview_scroller

        self.split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.split.set_wide_handle(False)
        self.split.set_start_child(self.source_pane)
        self.split.set_end_child(preview_scroller)
        self.split.set_resize_start_child(True)
        self.split.set_resize_end_child(False)
        self.split.set_position(420)
        self.append(self.split)

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        toolbar.add_css_class("editor-toolbar")
        toolbar.set_margin_start(10)
        toolbar.set_margin_end(10)
        toolbar.set_margin_top(5)
        toolbar.set_margin_bottom(5)
        self.title_label = Gtk.Label(xalign=0)
        self.title_label.set_ellipsize(3)
        toolbar.append(self.title_label)
        self.dirty_label = Gtk.Label(label="")
        self.dirty_label.add_css_class("dim-label")
        toolbar.append(self.dirty_label)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        toolbar.append(spacer)
        self.mask_button = Gtk.ToggleButton(label="mask")
        self.mask_button.set_active(self._mask_enabled)
        self.mask_button.set_tooltip_text("遮住光标窗口以外的行（不改变内容）")
        self.mask_button.connect("toggled", self._on_mask_toggled)
        toolbar.append(self.mask_button)
        self.expand_button = Gtk.Button(label="展开编辑")
        self.expand_button.set_tooltip_text("显示 Markdown 原文")
        self.expand_button.connect("clicked", lambda _b: self._toggle_source())
        toolbar.append(self.expand_button)
        self.preview_button = Gtk.Button(label="收起预览")
        self.preview_button.set_tooltip_text("隐藏 Markdown 预览")
        self.preview_button.connect("clicked", lambda _b: self._toggle_preview())
        toolbar.append(self.preview_button)
        save_btn = Gtk.Button(label="保存")
        save_btn.set_tooltip_text("保存（Ctrl+S）")
        save_btn.connect("clicked", lambda _b: self.save())
        toolbar.append(save_btn)
        self.append(toolbar)

        # Reading is the common case: start with the source pane folded away
        # and let the reader reveal it only when they want to edit.
        self.source_pane.set_visible(False)

        self.banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.banner.add_css_class("draft-banner")
        self.banner.set_margin_start(10)
        self.banner.set_margin_end(10)
        self.banner.set_margin_top(4)
        self.banner.set_margin_bottom(4)
        self.banner_label = Gtk.Label(xalign=0)
        self.banner_label.set_wrap(True)
        self.banner_label.set_hexpand(True)
        self.banner.append(self.banner_label)
        restore = Gtk.Button(label="恢复草稿")
        restore.connect("clicked", lambda _b: self._restore_draft())
        discard = Gtk.Button(label="丢弃草稿")
        discard.connect("clicked", lambda _b: self._discard_draft())
        self.banner.append(restore)
        self.banner.append(discard)
        self.banner.set_visible(bool(self._draft_text))
        self.append(self.banner)
        if self._draft_text:
            self.banner_label.set_text("发现未保存的草稿（比磁盘内容新）。")

        status = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        status.add_css_class("editor-status")
        self.status_label = Gtk.Label(xalign=0)
        self.status_label.set_hexpand(True)
        self.status_label.set_ellipsize(3)
        status.append(self.status_label)
        self.mode_label = Gtk.Label(label="")
        status.append(self.mode_label)
        self.append(status)

        self.command_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.command_bar.add_css_class("editor-command")
        self.command_label = Gtk.Label(xalign=0)
        self.command_label.set_hexpand(True)
        self.command_label.set_selectable(True)
        self.command_label.set_wrap(False)
        self.command_bar.append(self.command_label)
        self.command_bar.set_visible(
            bool(getattr(self.app.config, "vim_mode", False))
        )
        self.append(self.command_bar)

        self.buffer.connect("changed", self._on_changed)
        self.buffer.connect("mark-set", lambda *_a: self._update_status())
        self.buffer.connect("notify::modified", lambda *_a: self._update_status())
        self._setup_keys()
        self._assist = EditorAssist(
            self.view,
            self.buffer,
            lambda: self.app.config,
            typing_allowed=self._assist_typing_allowed,
        )
        # 工具栏在顶部、状态栏在底部；split 占满剩余空间。
        for child in (self.split, toolbar, self.banner, status, self.command_bar):
            self.remove(child)
        self.append(toolbar)
        self.append(self.banner)
        self.append(self.split)
        self.append(status)
        self.append(self.command_bar)
        self._update_title()

    def _setup_keys(self) -> None:
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_key)
        self.view.add_controller(controller)
        self.vim: vim.VimEngine | None = None
        if bool(getattr(self.app.config, "vim_mode", False)):
            self.vim = vim.VimEngine(
                self.view,
                on_status=self._update_status,
                on_save=self.save,
                on_quit=self.request_close,
                on_force_quit=self.force_close,
                on_reload=self.reload,
                clipboard=bool(getattr(self.app.config, "vim_clipboard", False)),
            )
            self.mode_label.set_text("-- NORMAL --")
        else:
            self.mode_label.set_text("普通编辑")

    def _assist_typing_allowed(self) -> bool:
        return self.vim is None or self.vim.mode == vim.INSERT

    def apply_editor_assist_settings(self) -> None:
        assist = getattr(self, "_assist", None)
        if assist is not None:
            assist.apply_settings()

    def _insert_time_shortcut(self, keyval, state) -> bool:
        matcher = getattr(getattr(self, "app", None), "_shortcut_matches", None)
        if not callable(matcher) or not matcher("insert_time", keyval, state):
            return False
        view = getattr(self, "view", None)
        if view is None or getattr(self, "buffer", None) is None:
            return False
        try:
            if not view.get_editable() or not view.is_sensitive():
                return False
        except Exception:
            return False
        if not self._assist_typing_allowed():
            return False
        insert_time_marker(self.buffer)
        return True

    def _on_key(self, _controller, keyval, _keycode, state) -> bool:
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        alt = bool(state & Gdk.ModifierType.ALT_MASK)
        name = Gdk.keyval_name(keyval) or ""
        if ctrl and name.lower() == "s":
            # Let the input method see the full Ctrl+S combination; the window
            # save controller handles saving in its bubble phase.
            return False
        assist = getattr(self, "_assist", None)
        if assist is not None and assist.handle_key(keyval, state):
            return True
        if self._insert_time_shortcut(keyval, state):
            return True
        if self.vim is None:
            return False
        if name in ("Escape", "Return", "BackSpace", "Delete", "Tab"):
            key = name
        else:
            code = Gdk.keyval_to_unicode(keyval)
            key = chr(code) if code else name
        handled = self.vim.handle_key(key, ctrl=ctrl, alt=alt)
        if handled:
            self._update_status()
        return handled

    # -- 状态 -------------------------------------------------------
    def tab_title(self) -> str:
        mark = "● " if self.dirty else ""
        return f"{mark}Carpe：{self.path.name}"

    def _update_title(self) -> None:
        if hasattr(self, "title_label"):
            self.title_label.set_text(f"Carpe · {self.path}")
        if hasattr(self, "dirty_label"):
            self.dirty_label.set_text("● 未保存" if self.dirty else "")
        if self.on_title_changed is not None:
            self.on_title_changed(self.tab_title())

    def _update_status(self) -> None:
        line, col = self._cursor()
        mode = ""
        if self.vim is not None:
            mode = self.vim.status_text()
        else:
            mode = "普通编辑"
        if hasattr(self, "status_label"):
            self.status_label.set_text(f"行 {line + 1}，列 {col + 1} · {self.path}")
        if hasattr(self, "mode_label"):
            self.mode_label.set_text(self.vim.mode if self.vim is not None else "普通编辑")
        if hasattr(self, "command_label") and self.vim is not None:
            self.command_label.set_text(self.vim.status_text())

    def _cursor(self) -> tuple[int, int]:
        it = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        return it.get_line(), it.get_line_offset()

    def _on_changed(self, *_args) -> None:
        self._refresh_special_tokens()
        if self._loading:
            return
        text = self._text()
        self.dirty = text != self._saved_text
        self._update_title()
        self._update_status()
        self._schedule_preview()
        if self._draft_timer is not None:
            GLib.source_remove(self._draft_timer)
        self._draft_timer = GLib.timeout_add(900, self._save_draft)

    def _text(self) -> str:
        return self.buffer.get_text(
            self.buffer.get_start_iter(), self.buffer.get_end_iter(), True
        )

    def _refresh_special_tokens(self) -> None:
        apply_token_tags(self.buffer, self._text())

    def _schedule_preview(self) -> None:
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
        self._preview_timer = GLib.timeout_add(250, self._update_preview)

    def _on_mask_toggled(self, button) -> None:
        self._mask_enabled = bool(button.get_active())
        self.mask_overlay.set_enabled(self._mask_enabled)
        if self._mask_enabled and not self.source_pane.get_visible():
            self._toggle_source()

    def apply_mask_settings(self) -> None:
        """Pick up colour/mode/window changes without changing this tab's switch."""
        try:
            self.mask_overlay.set_settings(
                color=self.app.config.mask_color,
                mode=self.app.config.mask_mode,
                window=self.app.config.mask_window,
            )
        except Exception as exc:
            diagnostics.report_exception(
                "CarpeEditor.apply_mask_settings", exc, level="warning"
            )

    def _toggle_source(self) -> None:
        visible = not self.source_pane.get_visible()
        if not visible:
            self._remember_split()
        if not visible and not self.preview_scroller.get_visible():
            self.preview_scroller.set_visible(True)
        self.source_pane.set_visible(visible)
        self._apply_pane_state(focus_source=visible)

    def _toggle_preview(self) -> None:
        visible = not self.preview_scroller.get_visible()
        if not visible:
            self._remember_split()
        focus_source = False
        if not visible and not self.source_pane.get_visible():
            self.source_pane.set_visible(True)
            focus_source = True
        self.preview_scroller.set_visible(visible)
        self._apply_pane_state(focus_source=focus_source)

    def _remember_split(self) -> None:
        if not self.source_pane.get_visible() or not self.preview_scroller.get_visible():
            return
        position = self.split.get_position()
        if position > 0:
            self._split_position = position

    def _apply_pane_state(self, *, focus_source: bool = False) -> None:
        source = self.source_pane.get_visible()
        preview = self.preview_scroller.get_visible()
        if source and preview:
            self.split.set_position(self._split_position)
        self.expand_button.set_label("收起编辑" if source else "展开编辑")
        self.expand_button.set_tooltip_text(
            "隐藏 Markdown 原文" if source else "显示 Markdown 原文"
        )
        self.preview_button.set_label("收起预览" if preview else "展开预览")
        self.preview_button.set_tooltip_text(
            "隐藏 Markdown 预览" if preview else "显示 Markdown 预览"
        )
        if focus_source:
            self.view.grab_focus()

    def _on_preview_map(self, _view) -> None:
        width = self.split.get_width()
        if width > 0:
            self.split.set_position(int(width * 0.55))
        self._update_preview()

    def _self_category_refs(self, text: str) -> list[int]:
        if self._file_id is None:
            return []
        ids: list[int] = []
        for match in CATEGORY_REF_RE.finditer(text or ""):
            file_id = int(match.group(1))
            if file_id == self._file_id and file_id not in ids:
                ids.append(file_id)
        return ids

    def _update_preview(self) -> bool:
        self._preview_timer = None
        if self._webview_cleaned:
            return False
        text = self._text()
        try:
            refs = self.app.file_refs_for_text(
                text, exclude_file_id=self._file_id
            )
            html = markdown_render.render_document(
                text,
                file_refs=refs,
                font_size=self.app.config.font_size,
                theme_mode=getattr(self.app, "resolved_theme", "light"),
            )
        except Exception as exc:
            self.preview.load_html(f"<pre>预览失败：{exc}</pre>", None)
            return False
        base = None
        self.preview.load_html(html, base)
        return False

    def cleanup_webviews(self) -> None:
        """Stop preview timers and release the WebView when this page leaves."""
        self._webview_cleaned = True
        for name in ("_draft_timer", "_preview_timer"):
            timer = getattr(self, name)
            if timer is not None:
                GLib.source_remove(timer)
                setattr(self, name, None)
        dispose_webview(self.preview)

    def _apply_source_scheme(self) -> None:
        """Match the source view to the resolved light/dark theme."""
        buffer = getattr(self, "buffer", None)
        manager = GtkSource.StyleSchemeManager.get_default()
        if buffer is None or manager is None:
            return
        mode = getattr(self.app, "resolved_theme", theme.THEME_LIGHT)
        for name in theme.source_style_scheme_names(mode):
            scheme = manager.get_scheme(name)
            if scheme is not None:
                buffer.set_style_scheme(scheme)
                return

    def apply_preview_theme(self) -> None:
        """Reload source colours and preview after a theme change."""
        self._apply_source_scheme()
        self._update_preview()

    def apply_preview_font_size(self, font_size: int | None = None) -> None:
        """Apply the configured size to an already-loaded Markdown preview."""
        if font_size is None:
            font_size = self.app.config.font_size
        px = markdown_render.preview_font_px(font_size)
        script = f"window.__categorySetFontSize && window.__categorySetFontSize({px:g});"
        try:
            self.preview.evaluate_javascript(
                script, -1, None, None, None, None, None
            )
        except Exception as exc:
            diagnostics.report_exception("CarpeEditor.apply_preview_font_size", exc, level="debug")

    def _on_open_file(self, _manager, value) -> None:
        try:
            file_id = int(value.to_string().strip())
        except (AttributeError, TypeError, ValueError):
            return
        # A reference in the preview is a navigation action, not an edit of
        # the current Carpe document; open the target in its own tab.
        self.app._open_file_new_tab(file_id)

    # -- 草稿与保存 -------------------------------------------------
    def _save_draft(self) -> bool:
        self._draft_timer = None
        if not self.dirty:
            return False
        try:
            self.app.history.save_draft(self.path, self._text())
        except Exception as exc:
            diagnostics.report_exception("CarpeEditor._save_draft", exc, level="warning")
        return False

    def _restore_draft(self) -> None:
        if not self._draft_text:
            return
        self._loading = True
        self.buffer.set_text(self._draft_text)
        self._loading = False
        self.dirty = True
        self.banner.set_visible(False)
        self._on_changed()
        self._update_preview()

    def _discard_draft(self) -> None:
        try:
            self.app.history.clear_draft(self.path)
        except Exception as exc:
            diagnostics.report_exception("CarpeEditor._discard_draft", exc, level="warning")
        self._draft_text = ""
        self.banner.set_visible(False)

    def save(self) -> bool:
        text = self._text()
        self_refs = self._self_category_refs(text)
        if self_refs:
            self.app._error(
                "不能引用当前文件自身："
                + "、".join(f"{{{{category:{file_id}}}}}" for file_id in self_refs)
            )
            return False
        if text == self._saved_text:
            self.dirty = False
            self.buffer.set_modified(False)
            self._update_title()
            return True
        old = self._saved_text
        if old:
            try:
                self.app.history.snapshot(
                    self.path,
                    old,
                    max_versions=max(1, int(getattr(self.app.config, "history_max_versions", 10))),
                    max_days=max(1, int(getattr(self.app.config, "history_max_days", 7))),
                )
            except Exception as exc:
                self.app.status.set_text(f"历史快照失败：{exc}")
        try:
            self._write_atomic(text)
        except OSError as exc:
            self.app._error(f"保存失败：{exc}")
            return False
        self._saved_text = text
        self.dirty = False
        self.buffer.set_modified(False)
        if self._draft_timer is not None:
            GLib.source_remove(self._draft_timer)
            self._draft_timer = None
        try:
            self.app.history.clear_draft(self.path)
        except Exception as exc:
            diagnostics.report_exception("CarpeEditor.save", exc, level="warning")
        self._draft_text = ""
        self._update_title()
        self._update_status()
        self.app.status.set_text(f"已保存：{self.path.name}")
        return True

    def _write_atomic(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = 0o644
        try:
            mode = self.path.stat().st_mode & 0o777
        except OSError:
            pass
        tmp = self.path.with_name(f".{self.path.name}.tmp-{os.getpid()}")
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, self.path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    # -- 关闭 -------------------------------------------------------
    def request_close(self) -> None:
        if hasattr(self.app, "_request_close_editor"):
            self.app._request_close_editor(self.path)

    def force_close(self) -> None:
        if hasattr(self.app, "_force_close_editor"):
            self.app._force_close_editor(self.path)
        else:
            self.request_close()

    def reload(self, force: bool = False) -> None:
        if self.dirty and not force:
            self.app.status.set_text("有未保存修改；用 :e! 放弃并重新加载")
            return
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            self.app._error(f"重新加载失败：{exc}")
            return
        self.buffer.set_text(text)
        self._saved_text = text
        self.dirty = False
        self.buffer.set_modified(False)
        self._draft_text = ""
        self.banner.set_visible(False)
        try:
            self.app.history.clear_draft(self.path)
        except Exception as exc:
            diagnostics.report_exception("CarpeEditor.reload", exc, level="warning")
        self._update_preview()
        self._update_title()
        self._update_status()
        self.app.status.set_text(f"已重新加载：{self.path.name}")

    def _on_copy_code(self, _manager, value) -> None:
        try:
            text = value.to_string()
        except Exception:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            provider = Gdk.ContentProvider.new_for_bytes(
                "text/plain;charset=utf-8", GLib.Bytes.new(text.encode("utf-8"))
            )
            display.get_clipboard().set_content(provider)
            self.app.status.set_text("代码已复制")

    def _on_open_link(self, _manager, value) -> None:
        try:
            uri = value.to_string()
        except Exception:
            return
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception:
            self.app.status.set_text(f"无法打开链接：{uri}")

    def _on_decide_policy(self, _view, decision, decision_type, *_args) -> bool:
        if decision_type == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri() if action else ""
            if uri and not uri.startswith("about:"):
                decision.ignore()
                try:
                    Gio.AppInfo.launch_default_for_uri(uri, None)
                except Exception as exc:
                    diagnostics.report_exception(
                        "CarpeEditor._on_decide_policy", exc, level="debug"
                    )
                return True
        return False


# Backward-compatible import for older plugins/tests.
MarkdownEditor = CarpeEditor
