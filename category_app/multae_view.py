"""内置 ``.multae`` 查看/编辑标签页。

这一层只依赖 ``multae`` 核心和 GTK，不依赖 category 的数据库。文本 packet
在标签页内编辑；图片直接预览；音频/视频先导出到临时文件，再交给外部程序。
外部程序编辑使用显式的“应用修改”，避免自动监听保存造成半写入覆盖。
"""

from __future__ import annotations

import mimetypes
import os
import tempfile
from pathlib import Path
from typing import Callable

import gi

_TYPELIB_DIR = Path(__file__).resolve().parent / "vendor" / "girepository-1.0"
if _TYPELIB_DIR.is_dir():
    _old = os.environ.get("GI_TYPELIB_PATH")
    if str(_TYPELIB_DIR) not in (_old or "").split(os.pathsep):
        os.environ["GI_TYPELIB_PATH"] = str(_TYPELIB_DIR) + (
            os.pathsep + _old if _old else ""
        )

gi.require_version("Gtk", "4.0")
gi.require_version("GtkSource", "5")
gi.require_version("WebKit", "6.0")
from gi.repository import Gdk, Gio, GLib, Gtk, GtkSource, Pango, WebKit  # noqa: E402

from . import multae  # noqa: E402
from .markdown_render import render_document  # noqa: E402
from .vim import VimEngine  # noqa: E402

_CSS_INSTALLED = False
_CSS = """
.multae-toolbar { border-bottom: 1px solid alpha(currentColor, 0.16); }
.multae-title { font-weight: 700; font-size: 1.05em; }
.multae-sub { opacity: 0.65; font-size: 0.9em; }
.multae-list { background: transparent; }
.multae-list row { padding: 5px 8px; }
.multae-badge { border-radius: 999px; padding: 0 7px; font-size: 0.82em; background: alpha(currentColor, 0.08); }
.multae-content { padding: 10px; }
.multae-packet-head { border-bottom: 1px solid alpha(currentColor, 0.12); padding-bottom: 6px; }
.multae-placeholder { padding: 32px; }
"""

_IMAGE_PREFIXES = ("image/",)
_VIDEO_PREFIXES = ("video/",)
_AUDIO_PREFIXES = ("audio/",)


def _install_css() -> None:
    global _CSS_INSTALLED
    if _CSS_INSTALLED:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(_CSS)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    _CSS_INSTALLED = True


def _human_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "K", "M", "G"):
        if size < 1024 or unit == "G":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def _role_label(role: str) -> str:
    return {
        "body": "正文",
        "caption": "说明",
        "cover": "封面",
        "attachment": "附件",
        "diagram": "图表",
        "transcript": "转写",
        "unknown": "未知",
    }.get(role, role)


def _is_text(fmt: str) -> bool:
    return fmt.startswith("text/") or fmt in (
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-yaml",
    )


def _is_markdown(fmt: str) -> bool:
    return fmt in ("text/markdown", "text/x-markdown")


def _suffix_for(fmt: str, fallback: str = ".bin") -> str:
    suffix = mimetypes.guess_extension(fmt or "", strict=False)
    if suffix:
        return suffix
    return {
        "text/markdown": ".md",
        "text/x-markdown": ".md",
        "text/plain": ".txt",
        "application/json": ".json",
        "image/jpeg": ".jpg",
        "image/svg+xml": ".svg",
        "video/mp4": ".mp4",
        "audio/mpeg": ".mp3",
    }.get(fmt, fallback)


class MultaeView(Gtk.Box):
    """查看/编辑一个 ``.multae`` 文件。"""

    def __init__(
        self,
        app,
        path: Path | str,
        *,
        on_title_changed: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        _install_css()
        self.app = app
        self.path = Path(path).expanduser().resolve(strict=False)
        self.on_title_changed = on_title_changed
        self.reader: multae.MultaeReader | None = None
        self.dirty = False
        self._drafts: dict[int, str] = {}
        self._selected_id: int | None = None
        self._pending_external: tuple[int, Path] | None = None
        self._tmpdir = Path(tempfile.mkdtemp(prefix="category-multae-"))
        self._suppress_selection = False
        self._preview_timer: int | None = None
        self._preview: WebKit.WebView | None = None
        self._preview_text: str | None = None
        self._source_view: GtkSource.View | None = None
        self._source_buffer: GtkSource.Buffer | None = None
        self._vim: VimEngine | None = None
        self._vim_status: Gtk.Label | None = None
        self._text_packet_id: int | None = None
        self._current_page: Gtk.Widget | None = None
        self._split_initialized = False

        self._build_toolbar()
        self._build_body()
        self.connect("destroy", self._on_destroy)
        # A zero-byte .multae is treated as a newly created document instead of
        # failing with "shorter than the header". A corrupt non-empty file still
        # goes through the normal validation error path.
        if self.path.is_file() and self.path.stat().st_size == 0:
            multae.write_multae(self.path, [])
        self._load_reader()

    # -- 构架 ---------------------------------------------------------
    def _build_toolbar(self) -> None:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.add_css_class("multae-toolbar")
        bar.set_margin_start(12)
        bar.set_margin_end(12)
        bar.set_margin_top(7)
        bar.set_margin_bottom(7)
        title = Gtk.Label(label=self.path.name, xalign=0)
        title.add_css_class("multae-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_hexpand(True)
        title.set_tooltip_text(str(self.path))
        self.title_label = title
        bar.append(title)

        self.verify_btn = Gtk.Button(label="校验")
        self.verify_btn.set_tooltip_text("校验文件头、表结构和每个 packet 的 CRC")
        self.verify_btn.connect("clicked", lambda _b: self._verify())
        bar.append(self.verify_btn)

        self.reload_btn = Gtk.Button(label="重新载入")
        self.reload_btn.set_tooltip_text("从磁盘重新读取容器")
        self.reload_btn.connect("clicked", lambda _b: self._reload_from_disk())
        bar.append(self.reload_btn)

        self.external_btn = Gtk.Button(label="用外部程序打开")
        self.external_btn.set_tooltip_text("导出当前 packet，编辑后回到这里点“应用外部修改”")
        self.external_btn.set_sensitive(False)
        self.external_btn.connect("clicked", lambda _b: self._open_external_selected())
        bar.append(self.external_btn)

        self.apply_btn = Gtk.Button(label="应用外部修改")
        self.apply_btn.set_tooltip_text("把外部程序写回临时文件的内容应用到当前 packet")
        self.apply_btn.set_sensitive(False)
        self.apply_btn.connect("clicked", lambda _b: self._apply_external())
        bar.append(self.apply_btn)

        self.add_text_btn = Gtk.Button(label="＋ 文本")
        self.add_text_btn.set_tooltip_text("在容器末尾添加一个空 Markdown packet")
        self.add_text_btn.connect("clicked", lambda _b: self._add_text_packet())
        bar.append(self.add_text_btn)
        self.append(bar)

    def _build_body(self) -> None:
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_wide_handle(False)
        paned.set_position(250)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        left.set_size_request(220, -1)
        left.append(self._section_label("packet"))
        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("multae-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-selected", self._on_row_selected)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.listbox)
        scroller.set_vexpand(True)
        left.append(scroller)
        self.list_count = Gtk.Label(label="", xalign=0)
        self.list_count.add_css_class("multae-sub")
        self.list_count.set_margin_start(8)
        self.list_count.set_margin_bottom(6)
        left.append(self.list_count)
        paned.set_start_child(left)

        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        self.placeholder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.placeholder.add_css_class("multae-placeholder")
        self.placeholder.set_valign(Gtk.Align.CENTER)
        self.placeholder.set_halign(Gtk.Align.CENTER)
        ph_title = Gtk.Label(label="选择一个 packet")
        ph_title.add_css_class("title-2")
        ph_hint = Gtk.Label(label="左侧列出容器里的所有内容")
        ph_hint.add_css_class("dim-label")
        self.placeholder.append(ph_title)
        self.placeholder.append(ph_hint)
        self.stack.add_named(self.placeholder, "empty")
        self.stack.set_visible_child_name("empty")
        paned.set_end_child(self.stack)
        self.append(paned)

    @staticmethod
    def _section_label(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("section-label")
        label.set_margin_start(8)
        label.set_margin_top(8)
        label.set_margin_bottom(4)
        return label

    # -- 读取与列表 ---------------------------------------------------
    def _load_reader(self, *, select_id: int | None = None) -> None:
        if select_id is None:
            select_id = self._selected_id
        old = self.reader
        if old is not None:
            old.close()
        self.reader = multae.MultaeReader(self.path)
        self._rebuild_list(select_id=select_id)

    def _rebuild_list(self, *, select_id: int | None = None) -> None:
        assert self.reader is not None
        self._suppress_selection = True
        child = self.listbox.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        packets = self.reader.packets
        for packet in packets:
            fmt = self.reader.formats[packet.format_id]
            role = self.reader.roles[packet.role_id]
            row = Gtk.ListBoxRow()
            row.packet = packet
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            id_label = Gtk.Label(label=f"#{packet.packet_id}", xalign=0)
            id_label.add_css_class("multae-sub")
            top.append(id_label)
            badge = Gtk.Label(label=_role_label(role))
            badge.add_css_class("multae-badge")
            top.append(badge)
            fmt_label = Gtk.Label(label=fmt, xalign=0)
            fmt_label.add_css_class("multae-sub")
            fmt_label.set_ellipsize(Pango.EllipsizeMode.END)
            fmt_label.set_hexpand(True)
            top.append(fmt_label)
            box.append(top)
            info = Gtk.Label(label=_human_size(packet.length), xalign=0)
            info.add_css_class("multae-sub")
            box.append(info)
            row.set_child(box)
            self.listbox.append(row)
        self.list_count.set_text(f"{len(packets)} 个 packet · {_human_size(self.path.stat().st_size)}")
        self._suppress_selection = False
        if not packets:
            self._selected_id = None
            self._show_placeholder("容器是空的", "点工具栏「＋ 文本」添加第一个 packet")
            return
        target = None
        if select_id is not None:
            target = next((row for row in self.listbox if getattr(row, "packet", None) and row.packet.packet_id == select_id), None)
        if target is None:
            target = self.listbox.get_row_at_index(0)
        if target is not None:
            self.listbox.select_row(target)

    def _add_text_packet(self) -> None:
        try:
            multae.append_packet(self.path, data=b"", format="text/markdown", role="body")
        except Exception as exc:
            self.app._error(f"添加文本 packet 失败：{exc}")
            return
        self._load_reader()
        if self.reader is None or not self.reader.packets:
            return
        packet_id = self.reader.packets[-1].packet_id
        self._select_packet(packet_id)
        if self._source_view is not None:
            self._source_view.grab_focus()
        self.app.status.set_text(f"已添加空文本 packet #{packet_id}")

    def _select_packet(self, packet_id: int) -> None:
        for row in self.listbox:
            packet = getattr(row, "packet", None)
            if packet is not None and packet.packet_id == packet_id:
                self._suppress_selection = True
                self.listbox.select_row(row)
                self._suppress_selection = False
                self._show_packet(packet)
                return

    def _on_row_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._suppress_selection or row is None:
            return
        packet = getattr(row, "packet", None)
        if packet is not None:
            self._show_packet(packet)

    # -- 内容分派 -----------------------------------------------------
    def _clear_page(self) -> None:
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
            self._preview_timer = None
        if self._current_page is not None:
            if self._current_page.get_parent() is self.stack:
                self.stack.remove(self._current_page)
            self._current_page = None
        self._preview = None
        self._preview_text = None
        self._source_view = None
        self._source_buffer = None
        self._vim = None
        self._text_packet_id = None
        self._text_split = None
        self._split_initialized = False

    def _show_placeholder(self, title: str, hint: str) -> None:
        self._clear_page()
        self.stack.set_visible_child_name("empty")
        self.external_btn.set_sensitive(False)
        self.apply_btn.set_sensitive(False)
        # 占位页的文字是固定的；空容器时临时改一下。
        labels = []
        child = self.placeholder.get_first_child()
        while child is not None:
            labels.append(child)
            child = child.get_next_sibling()
        if labels:
            labels[0].set_text(title)
        if len(labels) > 1:
            labels[1].set_text(hint)

    def _show_packet(self, packet: multae.PacketInfo) -> None:
        if self.reader is None:
            return
        self._selected_id = packet.packet_id
        self._clear_page()
        fmt = self.reader.format_of(packet)
        role = self.reader.role_of(packet)
        try:
            if _is_text(fmt):
                page = self._build_text_page(packet, fmt, role)
            elif fmt.startswith(_IMAGE_PREFIXES):
                page = self._build_image_page(packet, fmt, role)
            elif fmt.startswith(_VIDEO_PREFIXES) or fmt.startswith(_AUDIO_PREFIXES):
                page = self._build_media_page(packet, fmt, role)
            else:
                page = self._build_unknown_page(packet, fmt, role)
        except Exception as exc:
            page = self._build_error_page(packet, fmt, role, str(exc))
        self._current_page = page
        name = f"packet-{packet.packet_id}"
        self.stack.add_named(page, name)
        self.stack.set_visible_child_name(name)
        self.external_btn.set_sensitive(True)
        self.apply_btn.set_sensitive(
            self._pending_external is not None and self._pending_external[0] == packet.packet_id
        )

    def _build_error_page(
        self, packet: multae.PacketInfo, fmt: str, role: str, message: str
    ) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("multae-content")
        box.append(self._packet_header(packet, fmt, role))
        label = Gtk.Label(label=f"无法读取 packet：{message}", xalign=0)
        label.set_wrap(True)
        label.add_css_class("error")
        box.append(label)
        return box

    def _packet_header(self, packet: multae.PacketInfo, fmt: str, role: str) -> Gtk.Box:
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.add_css_class("multae-packet-head")
        title = Gtk.Label(label=f"packet #{packet.packet_id} · {_role_label(role)}", xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        meta = Gtk.Label(label=f"{fmt} · {_human_size(packet.length)}", xalign=1)
        meta.add_css_class("multae-sub")
        meta.set_hexpand(True)
        head.append(meta)
        return head

    # -- 文本 ---------------------------------------------------------
    def _original_text(self, packet: multae.PacketInfo) -> str:
        assert self.reader is not None
        raw = self.reader.read_packet(packet.packet_id)
        return raw.decode("utf-8", errors="replace")

    def _build_text_page(self, packet: multae.PacketInfo, fmt: str, role: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("multae-content")
        head = self._packet_header(packet, fmt, role)
        box.append(head)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", lambda _b: self._save_text())
        actions.append(save)
        hint = Gtk.Label(label="Ctrl+S 保存到容器；文本修改不会直接改写媒体 packet", xalign=0)
        hint.add_css_class("multae-sub")
        hint.set_hexpand(True)
        actions.append(hint)
        box.append(actions)

        buffer = GtkSource.Buffer()
        manager = GtkSource.LanguageManager.get_default()
        if manager is not None:
            language = manager.get_language("markdown" if _is_markdown(fmt) else "plaintext")
            if language is not None:
                buffer.set_language(language)
        scheme_manager = GtkSource.StyleSchemeManager.get_default()
        scheme = scheme_manager.get_scheme("Adwaita") if scheme_manager else None
        if scheme is None and scheme_manager is not None:
            scheme = scheme_manager.get_scheme("classic")
        if scheme is not None:
            buffer.set_style_scheme(scheme)
        text = self._drafts.get(packet.packet_id)
        if text is None:
            text = self._original_text(packet)
        self._loading_text = True
        buffer.set_text(text)
        buffer.set_modified(False)
        self._loading_text = False

        view = GtkSource.View(buffer=buffer)
        view.add_css_class("editor-source")
        view.set_monospace(True)
        view.set_show_line_numbers(bool(getattr(self.app.config, "vim_mode", False)))
        view.set_highlight_current_line(True)
        view.set_auto_indent(True)
        view.set_indent_width(4)
        view.set_tab_width(4)
        view.set_insert_spaces_instead_of_tabs(True)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_left_margin(8)
        view.set_right_margin(12)
        view.set_top_margin(6)
        view.set_bottom_margin(8)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(view)
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        scroller.set_min_content_width(240)

        self._source_view = view
        self._source_buffer = buffer
        self._text_packet_id = packet.packet_id

        if getattr(self.app.config, "vim_mode", False):
            status = Gtk.Label(label="-- NORMAL --", xalign=0)
            status.add_css_class("multae-sub")
            box.append(status)
            self._vim_status = status
            self._vim = VimEngine(
                view,
                on_status=self._update_vim_status,
                on_save=self._save_text,
                on_quit=self._request_close,
                on_force_quit=self._force_close,
                on_reload=self._reload_text_packet,
            )

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_text_key)
        view.add_controller(key)

        if _is_markdown(fmt):
            self._preview = WebKit.WebView()
            self._preview.set_hexpand(True)
            self._preview.set_vexpand(True)
            self._preview.get_user_content_manager().register_script_message_handler("copyCode")
            self._preview.get_user_content_manager().register_script_message_handler("openLink")
            self._preview.get_user_content_manager().connect(
                "script-message-received::copyCode", self._on_copy_code
            )
            self._preview.get_user_content_manager().connect(
                "script-message-received::openLink", self._on_open_link
            )
            self._preview.connect("map", self._on_preview_map)
            self._preview.connect("decide-policy", self._on_decide_policy)
            preview_scroller = Gtk.ScrolledWindow()
            preview_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            preview_scroller.set_child(self._preview)
            preview_scroller.set_hexpand(True)
            preview_scroller.set_vexpand(True)
            preview_scroller.set_min_content_width(220)
            split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            split.set_wide_handle(False)
            split.set_start_child(scroller)
            split.set_end_child(preview_scroller)
            split.set_resize_start_child(True)
            split.set_resize_end_child(False)
            split.set_position(238)
            split.connect("map", self._on_text_split_map)
            box.append(split)
            self._text_split = split
            self._preview_text = text
        else:
            box.append(scroller)

        buffer.connect("changed", self._on_text_changed)
        return box

    def _on_text_key(self, _controller, keyval, _keycode, state):
        if keyval == Gdk.KEY_s and (state & Gdk.ModifierType.CONTROL_MASK):
            self._save_text()
            return True
        return False

    def _on_text_changed(self, _buffer) -> None:
        if getattr(self, "_loading_text", False):
            return
        packet_id = self._text_packet_id
        if packet_id is None or self._source_buffer is None or self._selected_id is None:
            return
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(), self._source_buffer.get_end_iter(), True
        )
        if self.reader is None:
            return
        packet = self._packet(packet_id)
        if packet is None:
            return
        original = self._original_text(packet)
        if text == original:
            self._drafts.pop(packet_id, None)
        else:
            self._drafts[packet_id] = text
        self._update_dirty()
        if self._preview is not None:
            self._schedule_preview(text)

    def _schedule_preview(self, text: str) -> None:
        self._preview_text = text
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
        self._preview_timer = GLib.timeout_add(280, self._flush_preview)

    def _flush_preview(self) -> bool:
        self._preview_timer = None
        if self._preview is not None and self._preview_text is not None:
            self._preview.load_html(render_document(self._preview_text), None)
        return False

    def _on_text_split_map(self, split: Gtk.Paned) -> None:
        if self._split_initialized:
            return
        self._split_initialized = True
        width = split.get_width()
        if width > 400:
            split.set_position(max(220, int(width * 0.50)))

    def _on_preview_map(self, _widget) -> None:
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
            self._preview_timer = None
        if self._preview is not None and self._preview_text is not None:
            self._preview.load_html(render_document(self._preview_text), None)

    def _on_copy_code(self, _manager, value) -> None:
        try:
            text = value.to_string()
        except Exception:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        display.get_clipboard().set_content(
            Gdk.ContentProvider.new_for_bytes(
                "text/plain;charset=utf-8", GLib.Bytes.new(text.encode("utf-8"))
            )
        )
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
                except Exception:
                    pass
                return True
        return False

    # -- 保存与重载 ---------------------------------------------------
    def _packet(self, packet_id: int) -> multae.PacketInfo | None:
        if self.reader is None:
            return None
        return next((p for p in self.reader.packets if p.packet_id == packet_id), None)

    def _save_text(self) -> None:
        packet_id = self._text_packet_id
        if packet_id is None or self.reader is None:
            return
        packet = self._packet(packet_id)
        if packet is None:
            return
        text = self._drafts.get(packet_id)
        if text is None and self._source_buffer is not None:
            text = self._source_buffer.get_text(
                self._source_buffer.get_start_iter(), self._source_buffer.get_end_iter(), True
            )
            if text == self._original_text(packet):
                return
        if text is None:
            return
        try:
            multae.replace_packet(self.path, packet_id, data=text.encode("utf-8"))
        except Exception as exc:
            self.app._error(f"保存 packet 失败：{exc}")
            return
        self._drafts.pop(packet_id, None)
        self._pending_external = None
        self._reload_after_write(packet_id)
        self.app.status.set_text(f"已保存 packet #{packet_id}")

    def _reload_text_packet(self, force: bool = False) -> None:
        if self._text_packet_id is None:
            return
        if self._drafts and not force:
            self.app.status.set_text("有未保存修改；用 :e! 放弃并重新加载")
            return
        packet_id = self._text_packet_id
        self._drafts.pop(packet_id, None)
        self._reload_after_write(packet_id)

    def _reload_after_write(self, packet_id: int) -> None:
        self._load_reader(select_id=packet_id)
        self._update_dirty()

    def _reload_from_disk(self) -> None:
        if self.dirty:
            self.app._confirm(
                "未保存的修改",
                "重新载入会丢弃当前所有未保存的 packet 修改。",
                self._reload_from_disk_now,
                yes="放弃并重载",
            )
            return
        self._reload_from_disk_now()

    def _reload_from_disk_now(self) -> None:
        selected = self._selected_id
        try:
            self._load_reader(select_id=selected)
        except Exception as exc:
            self.app._error(f"重新载入失败：{exc}")
            return
        self._drafts.clear()
        self._update_dirty()
        if selected is not None:
            self._select_packet(selected)
        self.app.status.set_text("已重新载入")

    # -- 外部编辑 -----------------------------------------------------
    def _open_external_selected(self) -> None:
        if self._selected_id is None or self.reader is None:
            return
        packet = self._packet(self._selected_id)
        if packet is None:
            return
        fmt = self.reader.format_of(packet)
        target = self._tmpdir / f"packet-{packet.packet_id}{_suffix_for(fmt)}"
        try:
            draft = self._drafts.get(packet.packet_id)
            if draft is not None:
                target.write_text(draft, encoding="utf-8")
            else:
                self.reader.extract(packet.packet_id, target)
        except Exception as exc:
            self.app._error(f"导出 packet 失败：{exc}")
            return
        self._pending_external = (packet.packet_id, target)
        self.apply_btn.set_sensitive(True)
        self.app._open_external(target, fmt)
        self.app.status.set_text(f"已导出 packet #{packet.packet_id}；编辑后点“应用外部修改”")

    def _apply_external(self) -> None:
        if self._pending_external is None:
            return
        packet_id, target = self._pending_external
        if not target.exists():
            self.app._error(f"外部文件不存在：{target}")
            return
        try:
            data = target.read_bytes()
            multae.replace_packet(self.path, packet_id, data=data)
        except Exception as exc:
            self.app._error(f"应用外部修改失败：{exc}")
            return
        self._pending_external = None
        self.apply_btn.set_sensitive(False)
        self._drafts.pop(packet_id, None)
        self._reload_after_write(packet_id)
        self._select_packet(packet_id)
        self.app.status.set_text(f"已应用外部修改到 packet #{packet_id}")

    # -- 图片 / 媒体 / 未知 -------------------------------------------
    def _build_image_page(self, packet: multae.PacketInfo, fmt: str, role: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("multae-content")
        box.append(self._packet_header(packet, fmt, role))
        try:
            data = self.reader.read_packet(packet.packet_id) if self.reader else b""
            texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
            picture = Gtk.Picture.new_for_paintable(texture)
            picture.set_can_shrink(True)
            picture.set_hexpand(True)
            picture.set_vexpand(True)
            picture.set_halign(Gtk.Align.CENTER)
            picture.set_valign(Gtk.Align.CENTER)
            box.append(picture)
        except Exception as exc:
            box.append(self._dim(f"无法预览图片：{exc}"))
        hint = Gtk.Label(label="如需裁剪/替换，使用上方“用外部程序打开”，再“应用外部修改”。", xalign=0)
        hint.add_css_class("multae-sub")
        box.append(hint)
        return box

    def _build_media_page(self, packet: multae.PacketInfo, fmt: str, role: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("multae-content")
        box.append(self._packet_header(packet, fmt, role))
        icon_name = "video-x-generic-symbolic" if fmt.startswith(_VIDEO_PREFIXES) else "audio-x-generic-symbolic"
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(72)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_margin_top(24)
        box.append(icon)
        kind = "视频" if fmt.startswith(_VIDEO_PREFIXES) else "音频"
        label = Gtk.Label(label=f"{kind} packet · {_human_size(packet.length)}")
        label.add_css_class("title-3")
        label.set_halign(Gtk.Align.CENTER)
        box.append(label)
        hint = Gtk.Label(
            label="v0 内置查看器暂不在标签页内播放音视频；用上方“用外部程序打开”播放或编辑。",
            xalign=0.5,
        )
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        hint.set_max_width_chars(48)
        box.append(hint)
        return box

    def _build_unknown_page(self, packet: multae.PacketInfo, fmt: str, role: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("multae-content")
        box.append(self._packet_header(packet, fmt, role))
        box.append(self._dim("这个格式没有内置预览。"))
        hint = Gtk.Label(label="可以用“用外部程序打开”导出，编辑后应用外部修改。", xalign=0)
        hint.add_css_class("multae-sub")
        box.append(hint)
        return box

    def _dim(self, text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("dim-label")
        label.set_wrap(True)
        return label

    # -- 校验 / 标题 / 关闭 -------------------------------------------
    def _verify(self) -> None:
        if self.reader is None:
            return
        try:
            count = self.reader.verify()
        except Exception as exc:
            self.app._error(f"校验失败：{exc}")
            return
        self.app.status.set_text(f"校验通过：{count} 个 packet")

    def _update_dirty(self) -> None:
        dirty = bool(self._drafts)
        if dirty == self.dirty:
            self._notify_title()
            return
        self.dirty = dirty
        self._notify_title()

    def _notify_title(self) -> None:
        if self.on_title_changed is not None:
            self.on_title_changed(self.tab_title())

    def tab_title(self) -> str:
        return f"{self.path.name} ●" if self.dirty else self.path.name

    def _update_vim_status(self) -> None:
        if self._vim is not None and self._vim_status is not None:
            self._vim_status.set_text(self._vim.status_text())

    def _force_close(self) -> None:
        close = getattr(self.app, "_force_close_multae", None)
        if close is not None:
            close(self.path)

    def _request_close(self) -> None:
        close = getattr(self.app, "_request_close_multae", None)
        if close is not None:
            close(self.path)

    def _on_destroy(self, _widget) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
            self._preview_timer = None
        try:
            for child in self._tmpdir.iterdir():
                child.unlink(missing_ok=True)
            self._tmpdir.rmdir()
        except Exception:
            pass
