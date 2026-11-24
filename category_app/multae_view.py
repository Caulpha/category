"""内置 ``.multae`` 查看/编辑标签页。

这一层只依赖 ``multae`` 核心和 GTK，不依赖 category 的数据库。页面按 packet
顺序排成文档：文本 packet 可编辑，图片直接显示，视频在页面内播放，其余格式
显示为可点击的附件图标。图片/视频/附件可以通过工具栏、拖拽或剪贴板加入。
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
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
from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gtk, GtkSource, Pango, WebKit  # noqa: E402

from . import multae  # noqa: E402
from .markdown_render import render_document  # noqa: E402
from .vim import VimEngine  # noqa: E402

_CSS_INSTALLED = False
_CSS = """
.multae-toolbar { border-bottom: 1px solid alpha(currentColor, 0.16); }
.multae-title { font-weight: 700; font-size: 1.05em; }
.multae-sub { opacity: 0.65; font-size: 0.9em; }
.multae-badge { border-radius: 999px; padding: 0 7px; font-size: 0.82em; background: alpha(currentColor, 0.08); }
.multae-content { padding: 0; }
.multae-block { border: 1px solid alpha(currentColor, 0.10); border-radius: 10px; padding: 10px; }
.multae-source-chip { background: alpha(currentColor, 0.055); border: 1px solid alpha(currentColor, 0.16); border-radius: 8px; padding: 4px 6px; margin: 2px 0; }
.multae-source-chip.dragging { opacity: 0.45; }
.multae-source-thumb { border-radius: 5px; }
.multae-source-label { font-size: 0.9em; font-weight: 600; }
.multae-source-meta { opacity: 0.6; font-size: 0.82em; }
.multae-source-remove { min-width: 22px; min-height: 22px; padding: 0; }
.multae-vim-status { border-top: 1px solid alpha(currentColor, 0.14); padding: 4px 6px; font-family: monospace; font-size: 0.92em; }
.multae-packet-head { border-bottom: 1px solid alpha(currentColor, 0.12); padding-bottom: 6px; }
.multae-placeholder { padding: 32px; }
.multae-attachment { padding: 4px; }
"""

_IMAGE_PREFIXES = ("image/",)
_VIDEO_PREFIXES = ("video/",)
_AUDIO_PREFIXES = ("audio/",)
_EMBED_RE = re.compile(r"\{\{multae:(\d+)(?:\|([^{}]*))?\}\}")
_TEXT_EXTRA = (
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-yaml",
)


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


class _MediaAwareLineNumbers(GtkSource.GutterRenderer):
    """行号 renderer：媒体独占行不画行号，空白行仍然编号。

    GtkSourceView 自带行号会为每个 buffer 行编号，包括只放媒体锚点的行。
    这里用自定义 gutter 跳过“去掉 token 后为空”的行，同时保留真实行号，
    这样 Vim 的 `:N` 命令和显示号码仍然对应同一个 buffer 行。
    """

    def __init__(self) -> None:
        super().__init__()
        self.set_size_request(46, -1)
        self.set_visible(True)

    def do_snapshot_line(self, snapshot, lines, line: int) -> None:
        buffer = lines.get_buffer()
        start = buffer.get_iter_at_line(line)
        end = buffer.get_iter_at_line(line)
        if isinstance(start, tuple):
            start = start[1]
        if isinstance(end, tuple):
            end = end[1]
        if start is None or end is None:
            return
        end.forward_to_line_end()
        text = buffer.get_text(start, end, True)
        stripped = _EMBED_RE.sub("", text).strip()
        if text.strip() and not stripped:
            return
        y, _height = lines.get_line_yrange(
            line, GtkSource.GutterRendererAlignmentMode.FIRST
        )
        layout = self.get_view().create_pango_layout(str(line + 1))
        width, _height = layout.get_pixel_size()
        x = max(2, self.get_width() - width - 6)
        color = Gdk.RGBA()
        color.parse("#777777" if not lines.is_cursor(line) else "#333333")
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y + 1))
        snapshot.append_layout(layout, color)
        snapshot.restore()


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
    return fmt.startswith("text/") or fmt in _TEXT_EXTRA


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
    """一个 ``.multae`` 文件对应一个实例。"""

    def __init__(
        self,
        app,
        path: str | os.PathLike[str],
        *,
        on_title_changed: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        _install_css()
        self.app = app
        self.path = Path(path)
        self.on_title_changed = on_title_changed
        self.reader: multae.MultaeReader | None = None
        self.dirty = False
        self._drafts: dict[int, str] = {}
        self._pending_external: tuple[int, Path] | None = None
        self._apply_buttons: dict[int, Gtk.Button] = {}
        self._tmpdir = Path(tempfile.mkdtemp(prefix="category-multae-"))
        self._text_editors: dict[int, tuple[GtkSource.Buffer, GtkSource.View]] = {}
        self._source_chips: dict[int, list[Gtk.Widget]] = {}
        self._source_tags: dict[int, Gtk.TextTag] = {}
        self._line_number_renderers: dict[int, GtkSource.GutterRenderer] = {}
        self._text_previews: dict[int, WebKit.WebView] = {}
        self._preview_timers: dict[int, int] = {}
        self._preview_texts: dict[int, str] = {}
        self._vim_engines: dict[int, VimEngine] = {}
        self._vim_statuses: dict[int, Gtk.Label] = {}
        self._media_players: list[tuple[Gtk.Video, Gtk.MediaControls, Gtk.MediaFile]] = []
        self._blocks: dict[int, Gtk.Widget] = {}
        self._selected_id: int | None = None
        self._current_page: Gtk.Widget | None = None
        self._source_view: GtkSource.View | None = None
        self._source_buffer: GtkSource.Buffer | None = None
        self._text_packet_id: int | None = None
        self._active_text_pid: int | None = None
        self._legacy_migrated = False
        self._loaded_mtime_ns: int | None = None
        try:
            self._auto_preview = bool(
                self.app.config.data.get("multae", {}).get("auto_preview", False)
            )
        except Exception:
            self._auto_preview = False
        self._preview_stale: set[int] = set()
        self._vim: VimEngine | None = None
        self._vim_status: Gtk.Label | None = None

        # 0 字节文件是用户新建的常见情况：写成一个合法的空容器，而不是报
        # “file is shorter than the header”。
        if self.path.is_file() and self.path.stat().st_size == 0:
            try:
                multae.write_v1_document(self.path, "", [], allow_empty=True)
            except Exception:
                pass

        self._build_toolbar()
        self._build_body()
        self._load_reader()
        self.connect("destroy", self._on_destroy)

    # -- 界面 ---------------------------------------------------------
    def _build_toolbar(self) -> None:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bar.add_css_class("multae-toolbar")
        bar.set_margin_start(8)
        bar.set_margin_end(8)
        bar.set_margin_top(6)
        bar.set_margin_bottom(6)

        self.verify_btn = Gtk.Button(label="校验")
        self.verify_btn.set_tooltip_text("校验文件头、表结构和每个 packet 的 CRC")
        self.verify_btn.connect("clicked", lambda _b: self._verify())
        bar.append(self.verify_btn)

        self.reload_btn = Gtk.Button(label="重新载入")
        self.reload_btn.set_tooltip_text("丢弃未保存草稿并从磁盘重读")
        self.reload_btn.connect("clicked", lambda _b: self._reload_from_disk())
        bar.append(self.reload_btn)

        self.auto_preview_btn = Gtk.CheckButton(label="自动预览")
        self.auto_preview_btn.set_active(self._auto_preview)
        self.auto_preview_btn.set_tooltip_text(
            "打开后每次修改都刷新右侧预览；关闭后只在点击「刷新预览」或保存时更新"
        )
        self.auto_preview_btn.connect("toggled", self._on_auto_preview_toggled)
        bar.append(self.auto_preview_btn)

        self.refresh_preview_btn = Gtk.Button(label="刷新预览")
        self.refresh_preview_btn.set_tooltip_text("按当前编辑内容刷新右侧预览")
        self.refresh_preview_btn.connect("clicked", lambda _b: self._refresh_all_previews())
        self.refresh_preview_btn.set_sensitive(False)
        bar.append(self.refresh_preview_btn)

        self.add_text_btn = Gtk.Button(label="＋ 文本")
        self.add_text_btn.set_tooltip_text("在文档末尾添加一个 Markdown packet")
        self.add_text_btn.connect("clicked", lambda _b: self._add_text_packet())
        bar.append(self.add_text_btn)

        self.add_image_btn = Gtk.Button(label="＋ 图片")
        self.add_image_btn.set_tooltip_text("选择图片并插入文档")
        self.add_image_btn.connect("clicked", lambda _b: self._choose_media("image"))
        bar.append(self.add_image_btn)

        self.add_video_btn = Gtk.Button(label="＋ 视频")
        self.add_video_btn.set_tooltip_text("选择视频并插入文档，视频可以在页面内播放")
        self.add_video_btn.connect("clicked", lambda _b: self._choose_media("video"))
        bar.append(self.add_video_btn)

        self.add_file_btn = Gtk.Button(label="＋ 文件")
        self.add_file_btn.set_tooltip_text("选择任意文件作为附件插入")
        self.add_file_btn.connect("clicked", lambda _b: self._choose_media("file"))
        bar.append(self.add_file_btn)

        self.append(bar)

    def _on_auto_preview_toggled(self, button: Gtk.CheckButton) -> None:
        self._auto_preview = bool(button.get_active())
        try:
            self.app.config.data.setdefault("multae", {})["auto_preview"] = self._auto_preview
            self.app.config.save()
        except Exception:
            pass
        if self._auto_preview:
            self._refresh_all_previews()
            self.app.status.set_text("已开启自动预览")
        else:
            for packet_id, timer in list(self._preview_timers.items()):
                GLib.source_remove(timer)
                self._preview_stale.add(packet_id)
            self._preview_timers.clear()
            self._update_preview_controls()
            self.app.status.set_text("已关闭自动预览；修改后点「刷新预览」")

    def _update_preview_controls(self) -> None:
        stale = bool(self._preview_stale)
        self.refresh_preview_btn.set_sensitive(stale)
        if stale:
            self.refresh_preview_btn.add_css_class("suggested-action")
        else:
            self.refresh_preview_btn.remove_css_class("suggested-action")

    def _refresh_all_previews(self) -> None:
        packet_ids = list(self._preview_texts)
        if not packet_ids:
            self.app.status.set_text("当前没有可刷新的预览")
            return
        for packet_id in packet_ids:
            self._preview_stale.discard(packet_id)
            self._flush_preview(packet_id)
        self._update_preview_controls()
        self.app.status.set_text("已刷新预览")

    def _build_body(self) -> None:
        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)

        placeholder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        placeholder.add_css_class("multae-placeholder")
        placeholder.set_valign(Gtk.Align.CENTER)
        placeholder.set_halign(Gtk.Align.CENTER)
        title = Gtk.Label(label="文档是空的")
        title.add_css_class("title-2")
        hint = Gtk.Label(label="用工具栏「＋ 文本 / 图片 / 视频 / 文件」开始")
        hint.add_css_class("dim-label")
        hint.set_wrap(True)
        placeholder.append(title)
        placeholder.append(hint)
        self.stack.add_named(placeholder, "empty")

        self.doc_scroller = Gtk.ScrolledWindow()
        self.doc_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.doc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.doc_box.set_margin_start(12)
        self.doc_box.set_margin_end(12)
        self.doc_box.set_margin_top(12)
        self.doc_box.set_margin_bottom(16)
        self.doc_scroller.set_child(self.doc_box)
        self.stack.add_named(self.doc_scroller, "doc")
        self.append(self.stack)

        self._setup_drop(self)
        self._setup_paste(self)

    # -- 读写与重建 ---------------------------------------------------
    def _load_reader(self) -> None:
        old = self.reader
        if old is not None:
            old.close()
        self.reader = multae.MultaeReader(self.path)
        try:
            self._loaded_mtime_ns = self.path.stat().st_mtime_ns
        except OSError:
            self._loaded_mtime_ns = None
        self._rebuild_document()

    def _clear_document(self) -> None:
        for timer in self._preview_timers.values():
            GLib.source_remove(timer)
        self._preview_timers.clear()
        self._preview_texts.clear()
        self._preview_stale.clear()
        self._apply_buttons.clear()
        self._text_previews.clear()
        self._text_editors.clear()
        self._vim_engines.clear()
        self._vim_statuses.clear()
        self._dispose_media_players()
        self._blocks.clear()
        self._current_page = None
        self._source_view = None
        self._source_buffer = None
        self._text_packet_id = None
        self._active_text_pid = None
        self._source_chips.clear()
        self._source_tags.clear()
        self._line_number_renderers.clear()
        self._vim = None
        self._vim_status = None
        child = self.doc_box.get_first_child()
        while child is not None:
            self.doc_box.remove(child)
            child = self.doc_box.get_first_child()
        self._update_preview_controls()

    def _rebuild_document(self) -> None:
        assert self.reader is not None
        self._clear_document()
        packets = list(self.reader.packets)
        if not packets:
            self.stack.set_visible_child_name("empty")
            self._update_dirty()
            return
        text_packets = [
            packet for packet in packets if _is_text(self.reader.format_of(packet))
        ]
        self.stack.set_visible_child_name("doc")
        if not text_packets:
            label = Gtk.Label(
                label="文档里只有媒体 packet；先添加文本，媒体会插入到文本光标处。",
                xalign=0,
            )
            label.set_wrap(True)
            label.add_css_class("dim-label")
            label.set_margin_top(24)
            label.set_margin_start(24)
            self.doc_box.append(label)
            self._update_dirty()
            return
        for index, packet in enumerate(text_packets):
            if index:
                sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
                sep.set_margin_top(2)
                sep.set_margin_bottom(2)
                self.doc_box.append(sep)
            block = self._build_packet_block(packet)
            self.doc_box.append(block)
            self._blocks[packet.packet_id] = block
        if not self._legacy_migrated:
            self._auto_embed_unreferenced(text_packets)
            self._legacy_migrated = True
        self._update_dirty()
        # A WebView that has just been reparented may still have its old
        # document until the next frame.  Refresh once after the new widgets
        # have been mapped, not only from the one-shot ``map`` callback.
        GLib.timeout_add(80, self._refresh_previews)
        if self._selected_id in self._blocks:
            self._select_packet(self._selected_id)
        else:
            # Make the first text packet the active save target even before
            # the user clicks into it; otherwise the toolbar save button is a
            # no-op on a freshly opened document.
            self._select_packet(text_packets[0].packet_id)

    def _refresh_previews(self) -> bool:
        for packet_id in list(self._preview_texts):
            if packet_id in self._text_previews:
                if self._auto_preview or packet_id not in self._preview_stale:
                    self._flush_preview(packet_id)
        return False

    def _auto_embed_unreferenced(self, text_packets: list[multae.PacketInfo]) -> None:
        """把旧容器里尚未写进正文的媒体放到最后一个文本块末尾。

        v0 早期版本把媒体显示成独立块，没有位置信息。现在媒体只通过
        ``{{multae:<id>}}`` 引用出现在正文中，所以这里在内存里补上引用；
        用户保存文本 packet 后才会写回文件。
        """
        if self.reader is None or not text_packets:
            return
        referenced: set[int] = set()
        for packet in text_packets:
            pair = self._text_editors.get(packet.packet_id)
            if pair is None:
                continue
            buffer, _view = pair
            text = buffer.get_text(
                buffer.get_start_iter(), buffer.get_end_iter(), True
            )
            referenced.update(int(m.group(1)) for m in _EMBED_RE.finditer(text))
        unreferenced = [
            packet
            for packet in self.reader.packets
            if not _is_text(self.reader.format_of(packet))
            and packet.packet_id not in referenced
        ]
        if not unreferenced:
            return
        markdown_packets = [
            packet
            for packet in text_packets
            if _is_markdown(self.reader.format_of(packet))
        ]
        target = (markdown_packets or text_packets)[-1]
        pair = self._text_editors.get(target.packet_id)
        if pair is None:
            return
        buffer, _view = pair
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        tokens = [
            f"{{{{multae:{packet.packet_id}}}}}"
            for packet in unreferenced
            if f"{{{{multae:{packet.packet_id}}}}}" not in text
        ]
        if not tokens:
            return
        new_text = text.rstrip() + "\n\n" + "\n\n".join(tokens) + "\n"
        buffer.set_text(new_text)
        self._drafts[target.packet_id] = new_text
        self._update_dirty()
        if target.packet_id in self._text_previews:
            self._schedule_preview(new_text, target.packet_id)
        self.app.status.set_text("发现未嵌入媒体，已放到正文末尾；保存后写入")

    def _build_packet_block(self, packet: multae.PacketInfo) -> Gtk.Widget:
        assert self.reader is not None
        fmt = self.reader.format_of(packet)
        role = self.reader.role_of(packet)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.add_css_class("multae-block")
        box.append(self._packet_header(packet, fmt, role))
        if _is_text(fmt):
            box.append(self._build_text_editor(packet, fmt))
        elif fmt.startswith(_IMAGE_PREFIXES):
            box.append(self._build_image_block(packet, fmt))
        elif fmt.startswith(_VIDEO_PREFIXES):
            box.append(self._build_video_block(packet, fmt))
        else:
            box.append(self._build_attachment_block(packet, fmt))
        return box

    # -- 文本 packet ---------------------------------------------------
    def _build_text_editor(self, packet: multae.PacketInfo, fmt: str) -> Gtk.Widget:
        pid = packet.packet_id
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        save = Gtk.Button(label="保存")
        save.add_css_class("suggested-action")
        save.connect("clicked", lambda _b, packet_id=pid: self._save_text(packet_id))
        actions.append(save)
        hint = Gtk.Label(label="Ctrl+S 保存到容器；也可以直接拖入图片/视频，或按 Ctrl+V 粘贴截图")
        hint.add_css_class("multae-sub")
        hint.set_hexpand(True)
        hint.set_wrap(True)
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

        text = self._drafts.get(pid)
        if text is None:
            text = self._original_text(packet)
        buffer.set_text(text)
        buffer.set_modified(False)

        view = GtkSource.View(buffer=buffer)
        view.add_css_class("editor-source")
        view.set_monospace(True)
        view.set_show_line_numbers(False)
        gutter = view.get_gutter(Gtk.TextWindowType.LEFT)
        renderer = _MediaAwareLineNumbers()
        gutter.insert(renderer, 0)
        self._line_number_renderers[pid] = renderer
        buffer.connect("changed", lambda _b, g=gutter: g.queue_draw())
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
        scroller.set_min_content_height(320)

        self._text_editors[pid] = (buffer, view)
        view.connect("map", lambda _v, packet_id=pid: self._sync_source_chips(packet_id))
        buffer.connect("changed", lambda b, packet_id=pid: self._on_text_changed(b, packet_id))

        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda _c, packet_id=pid: self._on_text_focus(packet_id))
        view.add_controller(focus)

        key = Gtk.EventControllerKey()
        key.connect(
            "key-pressed",
            lambda c, k, code, state, packet_id=pid: self._on_text_key(
                c, k, code, state, packet_id
            ),
        )
        view.add_controller(key)
        self._setup_drop(view)
        self._setup_paste(view)

        if _is_markdown(fmt):
            preview = self._make_preview(pid)
            self._text_previews[pid] = preview
            self._preview_texts[pid] = text
            # ``map`` normally loads the first document, but a rebuild can
            # happen while the preview is already mapped.  Always schedule a
            # fresh load as well so a saved/reloaded text packet cannot leave
            # stale HTML from the previous draft on screen.
            GLib.idle_add(self._flush_preview, pid)

            preview_scroller = Gtk.ScrolledWindow()
            preview_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            preview_scroller.set_child(preview)
            preview_scroller.set_hexpand(True)
            preview_scroller.set_vexpand(True)
            preview_scroller.set_min_content_width(240)
            preview_scroller.set_min_content_height(320)

            split = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
            split.set_homogeneous(True)
            split.append(scroller)
            split.append(preview_scroller)
            box.append(split)
        else:
            box.append(scroller)

        if getattr(self.app.config, "vim_mode", False):
            status = Gtk.Label(label="-- NORMAL --", xalign=0)
            status.add_css_class("multae-vim-status")
            status.set_hexpand(True)
            status.set_selectable(True)
            status.set_wrap(False)
            status.set_tooltip_text("Vim 命令")
            box.append(status)
            self._vim_statuses[pid] = status
            self._vim_engines[pid] = VimEngine(
                view,
                on_status=lambda packet_id=pid: self._update_vim_status(packet_id),
                on_save=lambda packet_id=pid: self._save_text(packet_id),
                on_quit=self._request_close,
                on_force_quit=self._force_close,
                on_reload=lambda force=False, packet_id=pid: self._reload_text_packet(
                    packet_id, force
                ),
            )

        return box

    def _on_text_focus(self, packet_id: int) -> None:
        self._active_text_pid = packet_id
        self._text_packet_id = packet_id
        pair = self._text_editors.get(packet_id)
        if pair is not None:
            self._source_buffer, self._source_view = pair
        self._vim = self._vim_engines.get(packet_id)
        self._vim_status = self._vim_statuses.get(packet_id)

    def _sync_source_chips(self, packet_id: int) -> None:
        """把源码里的 ``{{multae:N}}`` 锚点变成紧凑的媒体块。

        文本本身仍保留锚点；用 invisible tag 隐藏它，并在同一位置放一个
        Gtk.TextChildAnchor 子控件。这样源码依然是可编辑的纯文本，只是
        媒体位置显示成缩略图/占位块，渲染仍由右侧预览负责。
        """
        pair = self._text_editors.get(packet_id)
        if pair is None or self.reader is None:
            return
        buffer, view = pair
        tag = self._source_tags.get(packet_id)
        if tag is None:
            tag = buffer.create_tag("multae-embed-anchor", invisible=True)
            self._source_tags[packet_id] = tag
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        for match in _EMBED_RE.finditer(text):
            media_id = int(match.group(1))
            # A token whose media packet is gone must stay visible: hiding it
            # would turn it into an undeletable invisible anchor.
            if self._packet(media_id) is None:
                continue
            start = buffer.get_iter_at_offset(match.start())
            end = buffer.get_iter_at_offset(match.end())
            if start.has_tag(tag):
                continue
            buffer.apply_tag(tag, start, end)
            anchor = buffer.create_child_anchor(start)
            chip = self._build_source_chip(
                packet_id, int(match.group(1)), match.group(2) or ""
            )
            view.add_child_at_anchor(chip, anchor)
            self._source_chips.setdefault(packet_id, []).append(chip)
        buffer.set_modified(False)

    def _media_title(self, media_id: int) -> str:
        """Return a human title for a media packet, without exposing ids.

        The wire format deliberately has no media ids.  The number used while
        editing is a session-only presentation id; it must never leak into the
        chip, status bar or preview.
        """
        packet = self._packet(media_id)
        if self.reader is not None and getattr(self.reader, "version", 0) == multae.VERSION_V1:
            index = media_id - 2
            if 0 <= index < len(getattr(self.reader, "_v1_media", ())):
                title = (self.reader._v1_media[index].title or "").strip()
                if title:
                    return title
        fmt = self.reader.format_of(packet) if packet is not None else ""
        if fmt.startswith("image/"):
            return "图片"
        if fmt.startswith("video/"):
            return "视频"
        if fmt.startswith("audio/"):
            return "音频"
        return "文件"

    def _build_source_chip(self, packet_id: int, media_id: int, meta: str) -> Gtk.Widget:
        assert self.reader is not None
        packet = self._packet(media_id)
        fmt = self.reader.format_of(packet) if packet is not None else ""
        chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        chip.add_css_class("multae-source-chip")
        chip.set_can_focus(False)
        chip.set_size_request(220, -1)
        if fmt.startswith(_IMAGE_PREFIXES) and packet is not None:
            try:
                texture = Gdk.Texture.new_from_bytes(
                    GLib.Bytes.new(self.reader.read_packet(media_id))
                )
                picture = Gtk.Picture.new_for_paintable(texture)
                picture.set_size_request(72, 48)
                picture.set_content_fit(Gtk.ContentFit.COVER)
                picture.add_css_class("multae-source-thumb")
                chip.append(picture)
            except Exception:
                chip.append(Gtk.Image.new_from_icon_name("image-x-generic-symbolic"))
            label = "图片"
        elif fmt.startswith(_VIDEO_PREFIXES):
            icon = Gtk.Image.new_from_icon_name("video-x-generic-symbolic")
            icon.set_pixel_size(28)
            chip.append(icon)
            label = "视频"
        elif fmt.startswith(_AUDIO_PREFIXES):
            icon = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
            icon.set_pixel_size(28)
            chip.append(icon)
            label = "音频"
        else:
            icon = Gtk.Image.new_from_icon_name("text-x-generic-symbolic")
            icon.set_pixel_size(28)
            chip.append(icon)
            label = "文件"
        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        text_box.set_hexpand(True)
        name = Gtk.Label(label=self._media_title(media_id), xalign=0)
        name.add_css_class("multae-source-label")
        text_box.append(name)
        detail = fmt or "未知类型"
        if meta:
            detail += f" · {meta}"
        meta_label = Gtk.Label(label=detail, xalign=0)
        meta_label.add_css_class("multae-source-meta")
        meta_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        meta_label.set_max_width_chars(24)
        text_box.append(meta_label)
        chip.append(text_box)
        chip.set_tooltip_text("拖动调整媒体顺序")
        drag_source = Gtk.DragSource.new()
        drag_source.set_actions(Gdk.DragAction.MOVE)
        drag_source.connect(
            "prepare",
            lambda _source, _x, _y, m=media_id: self._source_chip_content(m),
        )
        drag_source.connect(
            "drag-begin",
            lambda _source, _drag, c=chip: c.add_css_class("dragging"),
        )
        drag_source.connect(
            "drag-end",
            lambda _source, _drag, _delete, c=chip: c.remove_css_class("dragging"),
        )
        chip.add_controller(drag_source)
        drop_target = Gtk.DropTarget.new(GObject.TYPE_INT, Gdk.DragAction.MOVE)
        drop_target.connect(
            "drop",
            lambda _target, value, _x, _y, p=packet_id, m=media_id: self._on_source_chip_drop(
                p, m, value
            ),
        )
        chip.add_controller(drop_target)

        remove = Gtk.Button(label="×")
        remove.add_css_class("flat")
        remove.add_css_class("multae-source-remove")
        remove.set_tooltip_text("从正文移除这个媒体块")
        remove.connect(
            "clicked",
            lambda _b, p=packet_id, m=media_id: self._delete_embed_token(p, m),
        )
        chip.append(remove)
        return chip

    def _source_chip_content(self, media_id: int):
        # Deliberately not text/plain: GtkSourceView has its own text drop
        # target, and a string payload would be inserted as the bare id.
        value = GObject.Value()
        value.init(GObject.TYPE_INT)
        value.set_int(int(media_id))
        return Gdk.ContentProvider.new_for_value(value)

    def _on_source_chip_drop(self, packet_id: int, media_id: int, value) -> bool:
        try:
            source_id = int(value)
        except (TypeError, ValueError):
            return False
        if source_id == media_id:
            return False
        self._reorder_embed_tokens(source_id, media_id)
        return True

    def _delete_embed_token(self, packet_id: int, media_id: int) -> None:
        self._remove_embed(media_id)

    def _remove_embed(self, media_id: int) -> None:
        """Remove every inline reference and delete the media packet itself."""
        if not media_id:
            return
        packet = self._packet(media_id)
        if packet is not None and _is_text(self.reader.format_of(media_id)):
            return

        target_id = self._text_packet_id
        token_re = re.compile(r"\{\{multae:%d(?:\|[^{}]*)?\}\}" % media_id)
        raw_texts: dict[int, str] = {}
        texts: dict[int, str] = {}
        changed = False
        for text_packet in self.reader.packets:
            pid = text_packet.packet_id
            if not _is_text(self.reader.format_of(pid)):
                continue
            pair = self._text_editors.get(pid)
            if pair is not None:
                buffer, _view = pair
                text = buffer.get_text(
                    buffer.get_start_iter(), buffer.get_end_iter(), True
                )
            else:
                text = self._original_text(text_packet)
            raw_texts[pid] = text
            new_text = token_re.sub("", text)
            changed = changed or new_text != text
            texts[pid] = new_text

        if packet is None and not changed:
            self.app.status.set_text("找不到媒体")
            return

        try:
            # Persist unsaved text before deleting from disk.  Otherwise the
            # delete rewrites the container from the old text packet and the
            # user's last keystrokes disappear.
            for pid, text in raw_texts.items():
                current = self._packet(pid)
                if current is not None and text != self._original_text(current):
                    multae.replace_packet(self.path, pid, data=text.encode("utf-8"))
            if packet is None or getattr(self.reader, "version", 0) != multae.VERSION_V1:
                # v0 delete_packet keeps the remaining packets verbatim and
                # has no notion of inline anchors, so strip the token first.
                # A missing packet also needs the same cleanup in both versions.
                for pid, text in texts.items():
                    current = self._packet(pid)
                    if current is not None and text != self._original_text(current):
                        multae.replace_packet(self.path, pid, data=text.encode("utf-8"))
            if packet is not None:
                # v1 delete_packet removes the media and its anchors; it is
                # also safe for v0 now that the token has been stripped.
                multae.delete_packet(self.path, media_id)
        except Exception as exc:
            self.app._error(f"删除媒体失败：{exc}")
            return

        self._pending_external = None
        self._load_reader()
        if target_id is not None:
            text_packets = [
                item
                for item in self.reader.packets
                if _is_text(self.reader.format_of(item))
            ]
            if text_packets:
                self._select_packet(text_packets[0].packet_id)
        self._update_dirty()
        self.app.status.set_text("已移除媒体")

    def _on_text_changed(self, _buffer, packet_id: int) -> None:
        pair = self._text_editors.get(packet_id)
        if pair is None or self.reader is None:
            return
        buffer, _view = pair
        packet = self._packet(packet_id)
        if packet is None:
            return
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        original = self._original_text(packet)
        if text == original:
            self._drafts.pop(packet_id, None)
        else:
            self._drafts[packet_id] = text
        self._update_dirty()
        if packet_id in self._text_previews:
            self._schedule_preview(text, packet_id)

    def _schedule_preview(self, text: str, packet_id: int) -> None:
        self._preview_texts[packet_id] = text
        if not self._auto_preview:
            self._preview_stale.add(packet_id)
            self._update_preview_controls()
            return
        timer = self._preview_timers.pop(packet_id, None)
        if timer is not None:
            GLib.source_remove(timer)
        self._preview_timers[packet_id] = GLib.timeout_add(
            280, lambda: self._flush_preview(packet_id)
        )

    def _make_preview(self, packet_id: int) -> WebKit.WebView:
        preview = WebKit.WebView()
        preview.set_hexpand(True)
        preview.set_vexpand(True)
        manager = preview.get_user_content_manager()
        manager.register_script_message_handler("copyCode")
        manager.register_script_message_handler("openLink")
        manager.register_script_message_handler("multae")
        manager.connect("script-message-received::copyCode", self._on_copy_code)
        manager.connect("script-message-received::openLink", self._on_open_link)
        manager.connect("script-message-received::multae", self._on_multae_message)
        preview.connect("map", lambda _w, pid=packet_id: self._on_preview_map(pid))
        preview.connect("decide-policy", self._on_decide_policy)
        return preview

    def _load_preview_html(self, packet_id: int) -> bool:
        preview = self._text_previews.get(packet_id)
        text = self._preview_texts.get(packet_id)
        if preview is not None and text is not None:
            preview.load_html(self._render_text(text), None)
        return False

    def _flush_preview(self, packet_id: int) -> bool:
        self._preview_timers.pop(packet_id, None)
        self._preview_stale.discard(packet_id)
        self._update_preview_controls()
        preview = self._text_previews.get(packet_id)
        text = self._preview_texts.get(packet_id)
        if preview is None or text is None:
            return False
        # WebKitGTK sometimes keeps displaying the previous document after a
        # rapid edit/undo sequence, even though load_html() was called on the
        # same view.  Replacing the view guarantees that the old document (and
        # its stale tokens) cannot survive the refresh.
        parent = preview.get_parent()
        if parent is not None:
            replacement = self._make_preview(packet_id)
            parent.set_child(replacement)
            self._text_previews[packet_id] = replacement
            GLib.idle_add(self._load_preview_html, packet_id)
        else:
            self._load_preview_html(packet_id)
        return False

    def _on_preview_map(self, packet_id: int) -> None:
        timer = self._preview_timers.pop(packet_id, None)
        if timer is not None:
            GLib.source_remove(timer)
        if not self._auto_preview and packet_id in self._preview_stale:
            return
        self._load_preview_html(packet_id)

    def _render_text(self, text: str) -> str:
        embeds: dict[int, tuple[str, bytes]] = {}
        if self.reader is not None:
            for match in _EMBED_RE.finditer(text):
                packet_id = int(match.group(1))
                if packet_id in embeds:
                    continue
                packet = self._packet(packet_id)
                if packet is None:
                    continue
                try:
                    embeds[packet_id] = (
                        self.reader.format_of(packet),
                        self.reader.read_packet(packet_id),
                    )
                except Exception:
                    continue
        return render_document(text, embeds)

    def _on_text_key(self, _controller, keyval, _keycode, state, packet_id: int) -> bool:
        if keyval == Gdk.KEY_s and (state & Gdk.ModifierType.CONTROL_MASK):
            self._save_text(packet_id)
            return True
        return False

    # -- 图片 / 视频 / 附件 -------------------------------------------
    def _build_image_block(self, packet: multae.PacketInfo, fmt: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        try:
            data = self.reader.read_packet(packet.packet_id)
            texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
            picture = Gtk.Picture.new_for_paintable(texture)
            picture.set_can_shrink(True)
            picture.set_size_request(-1, 320)
            box.append(picture)
        except Exception as exc:
            box.append(self._dim(f"无法预览图片：{exc}"))
        box.append(self._media_actions(packet, fmt))
        return box

    def _build_video_block(self, packet: multae.PacketInfo, fmt: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        target = self._tmpdir / f"video-{packet.packet_id}{_suffix_for(fmt)}"
        try:
            self.reader.extract(packet.packet_id, target)
            media = Gtk.MediaFile.new_for_filename(str(target))
            video = Gtk.Video.new_for_media_stream(media)
            video.set_autoplay(False)
            video.set_loop(False)
            video.set_size_request(-1, 280)
            video.set_hexpand(True)
            controls = Gtk.MediaControls(media_stream=media)
            controls.set_hexpand(True)
            box.append(video)
            box.append(controls)
            self._media_players.append((video, controls, media))
        except Exception as exc:
            box.append(self._dim(f"无法播放视频：{exc}"))
        box.append(self._media_actions(packet, fmt))
        return box

    def _build_attachment_block(self, packet: multae.PacketInfo, fmt: str) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        if fmt.startswith(_AUDIO_PREFIXES):
            icon_name = "audio-x-generic-symbolic"
        elif fmt.startswith(_IMAGE_PREFIXES):
            icon_name = "image-x-generic-symbolic"
        else:
            icon_name = "text-x-generic-symbolic"
        button = Gtk.Button()
        button.add_css_class("flat")
        button.add_css_class("multae-attachment")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        image = Gtk.Image.new_from_icon_name(icon_name)
        image.set_pixel_size(42)
        row.append(image)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.append(Gtk.Label(label=f"{fmt} · {_human_size(packet.length)}", xalign=0))
        hint = Gtk.Label(label="点击用外部程序打开", xalign=0)
        hint.add_css_class("multae-sub")
        text.append(hint)
        row.append(text)
        button.set_child(row)
        button.connect("clicked", lambda _b, p=packet: self._open_packet_external(p))
        box.append(button)
        return box

    def _media_actions(self, packet: multae.PacketInfo, fmt: str) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        button = Gtk.Button(label="用外部程序打开")
        button.connect("clicked", lambda _b, p=packet: self._open_packet_external(p))
        row.append(button)
        apply_button = Gtk.Button(label="应用外部修改")
        apply_button.set_tooltip_text("把外部程序修改后的临时文件写回这个 packet")
        apply_button.set_sensitive(False)
        apply_button.connect("clicked", lambda _b: self._apply_external())
        row.append(apply_button)
        self._apply_buttons[packet.packet_id] = apply_button
        hint = Gtk.Label(label=f"{fmt} · {_human_size(packet.length)}", xalign=1)
        hint.add_css_class("multae-sub")
        hint.set_hexpand(True)
        row.append(hint)
        return row

    # -- 添加内容 -----------------------------------------------------
    def _add_text_packet(self) -> None:
        try:
            if self.reader is None or not self.reader.packets:
                # An empty v1 document has no TEXT packet to append to.  Write
                # one minimal text packet directly instead of relying on the
                # empty-payload append path, which intentionally writes zero
                # packets for an empty container.
                multae.write_v1_document(self.path, "\n", [], atomic=True)
            else:
                multae.append_packet(
                    self.path, data=b"", format="text/markdown", role="body"
                )
        except Exception as exc:
            self.app._error(f"添加文本 packet 失败：{exc}")
            return
        self._load_reader()
        if self.reader is None or not self.reader.packets:
            return
        text_packets = [
            packet
            for packet in self.reader.packets
            if _is_text(self.reader.format_of(packet))
        ]
        if not text_packets:
            return
        packet_id = text_packets[-1].packet_id
        self._select_packet(packet_id)
        view = self._source_view
        if view is not None:
            view.grab_focus()
        self.app.status.set_text("已添加正文")

    def _choose_media(self, kind: str) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        if kind == "image":
            dialog.set_title("选择图片")
            file_filter = Gtk.FileFilter()
            file_filter.set_name("图片")
            file_filter.add_mime_type("image/*")
            dialog.set_default_filter(file_filter)
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(file_filter)
            dialog.set_filters(filters)
        elif kind == "video":
            dialog.set_title("选择视频")
            file_filter = Gtk.FileFilter()
            file_filter.set_name("视频")
            file_filter.add_mime_type("video/*")
            dialog.set_default_filter(file_filter)
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(file_filter)
            dialog.set_filters(filters)
        else:
            dialog.set_title("选择文件")
        dialog.open(self.get_root(), None, lambda d, result: self._on_file_chosen(d, result))

    def _on_file_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file is not None:
            self._append_gio_file(file)

    def _append_gio_file(self, file: Gio.File) -> None:
        try:
            path = file.get_path()
            if path is not None:
                data = Path(path).read_bytes()
                name = Path(path).name
            else:
                ok, contents, _etag = file.load_contents(None)
                if not ok:
                    raise OSError("无法读取文件")
                data = bytes(contents)
                name = file.get_basename() or "file"
            fmt = mimetypes.guess_type(name)[0]
            if not fmt:
                info = file.query_info(
                    "standard::content-type", Gio.FileQueryInfoFlags.NONE, None
                )
                fmt = info.get_content_type()
            if not fmt:
                fmt = "application/octet-stream"
        except Exception as exc:
            self.app._error(f"读取文件失败：{exc}")
            return
        self._append_media(data, fmt)

    def _append_media(self, data: bytes, fmt: str) -> None:
        self._insert_media_at_cursor(data, fmt or "application/octet-stream")

    def _target_text_packet(self) -> int | None:
        """返回当前应接收内联媒体的文本 packet。"""
        if self._active_text_pid in self._text_editors:
            return self._active_text_pid
        if self._text_packet_id in self._text_editors:
            return self._text_packet_id
        if self._text_editors:
            return next(reversed(self._text_editors))
        # 空容器或只有媒体：先建一个文本 packet 作为正文。
        try:
            multae.append_packet(
                self.path, data=b"", format="text/markdown", role="body"
            )
        except Exception as exc:
            self.app._error(f"添加文本 packet 失败：{exc}")
            return None
        self._load_reader()
        text_packets = [
            packet
            for packet in (self.reader.packets if self.reader else [])
            if _is_text(self.reader.format_of(packet))
        ]
        if not text_packets:
            return None
        packet_id = text_packets[-1].packet_id
        self._select_packet(packet_id)
        return packet_id

    def _insert_media_at_cursor(self, data: bytes, fmt: str) -> None:
        packet_id = self._target_text_packet()
        if packet_id is None:
            return
        pair = self._text_editors.get(packet_id)
        if pair is None:
            return
        buffer, view = pair
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        if packet_id == self._active_text_pid or packet_id == self._text_packet_id:
            offset = buffer.get_iter_at_mark(buffer.get_insert()).get_offset()
        else:
            offset = len(text)
        offset = max(0, min(offset, len(text)))

        try:
            multae.append_packet(
                self.path, data=data, format=fmt, role="attachment"
            )
        except Exception as exc:
            self.app._error(f"插入 {fmt or '文件'} 失败：{exc}")
            return
        try:
            probe = multae.MultaeReader(self.path)
            media_id = probe.packets[-1].packet_id if probe.packets else None
            probe.close()
        except Exception as exc:
            self.app._error(f"读取新媒体 packet 失败：{exc}")
            return
        if media_id is None:
            return

        token = f"{{{{multae:{media_id}}}}}"
        before, after = text[:offset], text[offset:]
        prefix = ""
        if before and not before.endswith("\n\n"):
            prefix = "\n" if before.endswith("\n") else "\n\n"
        suffix = ""
        if after and not after.startswith("\n\n"):
            suffix = "\n" if after.startswith("\n") else "\n\n"
        insertion = prefix + token + suffix
        new_text = before + insertion + after
        cursor_offset = offset + len(prefix) + len(token)
        buffer.set_text(new_text)

        try:
            multae.replace_packet(self.path, packet_id, data=new_text.encode("utf-8"))
        except Exception as exc:
            self.app._error(f"写入文本 packet 失败：{exc}")
            return
        self._drafts.pop(packet_id, None)
        self._load_reader()
        self._select_packet(packet_id)
        pair = self._text_editors.get(packet_id)
        if pair is not None:
            new_buffer, new_view = pair
            new_buffer.place_cursor(
                new_buffer.get_iter_at_offset(min(cursor_offset, len(new_text)))
            )
            new_view.grab_focus()
        self.app.status.set_text(
            f"已插入 {fmt or '文件'} 到光标处（{self._media_title(media_id)}）"
        )

    # -- 拖拽 / 粘贴 ---------------------------------------------------
    def _setup_drop(self, widget: Gtk.Widget) -> None:
        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        target.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        target.connect("drop", self._on_drop_files)
        widget.add_controller(target)

    def _on_drop_files(self, _target, value, _x: float, _y: float) -> bool:
        files = value.get_files()
        if not files:
            return False
        for file in files:
            self._append_gio_file(file)
        return True

    def _setup_paste(self, widget: Gtk.Widget) -> None:
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect("key-pressed", self._on_paste_key)
        widget.add_controller(controller)

    def _on_paste_key(self, controller, keyval, _keycode, state) -> bool:
        if keyval != Gdk.KEY_v or not (state & Gdk.ModifierType.CONTROL_MASK):
            return False
        widget = controller.get_widget()
        if widget is None:
            return False
        clipboard = widget.get_clipboard()
        formats = clipboard.get_formats()
        if formats.contain_gtype(Gdk.FileList):
            clipboard.read_value_async(
                Gdk.FileList, GLib.PRIORITY_DEFAULT, None, self._on_paste_file_list
            )
            return True
        if formats.contain_mime_type("text/uri-list") and not formats.contain_mime_type(
            "text/plain"
        ):
            clipboard.read_text_async(None, self._on_paste_uri_list)
            return True
        if formats.contain_gtype(Gdk.Texture):
            clipboard.read_texture_async(None, self._on_paste_texture)
            return True
        if formats.contain_mime_type("text/plain"):
            clipboard.read_text_async(None, self._on_paste_text)
            return True
        return False

    def _paste_buffer(self) -> tuple[int, Gtk.SourceBuffer] | None:
        packet_id = self._active_text_pid or self._text_packet_id
        if packet_id is None:
            packet_id = self._target_text_packet()
        if packet_id is None:
            return None
        pair = self._text_editors.get(packet_id)
        if pair is None:
            return None
        return packet_id, pair[0]

    def _on_paste_text(self, clipboard: Gdk.Clipboard, result) -> None:
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            return
        if not text:
            return
        target = self._paste_buffer()
        if target is None:
            return
        packet_id, buffer = target
        matches = list(_EMBED_RE.finditer(text))
        if not matches:
            if buffer.get_has_selection():
                buffer.delete_selection(True, True)
            buffer.insert_at_cursor(text)
            return

        if self.reader is None:
            return
        mapping: dict[int, int] = {}
        for match in matches:
            old_id = int(match.group(1))
            if old_id in mapping:
                continue
            packet = self._packet(old_id)
            if packet is None or _is_text(self.reader.format_of(packet)):
                continue
            try:
                data = self.reader.read_packet(old_id)
                multae.append_packet(
                    self.path,
                    data=data,
                    format=self.reader.format_of(packet),
                    role=self.reader.role_of(packet),
                )
                probe = multae.MultaeReader(self.path)
                new_id = probe.packets[-1].packet_id if probe.packets else None
                probe.close()
            except Exception as exc:
                self.app._error(f"复制媒体失败：{exc}")
                return
            if new_id is not None:
                mapping[old_id] = new_id
        if not mapping:
            self.app.status.set_text("剪贴板里的媒体引用已失效")
            return
        self._load_reader()

        def replace(match: re.Match[str]) -> str:
            old_id = int(match.group(1))
            new_id = mapping.get(old_id)
            if new_id is None:
                return ""
            meta = match.group(2)
            return f"{{{{multae:{new_id}{'|' + meta if meta else ''}}}}}"

        new_text = _EMBED_RE.sub(replace, text)
        target = self._paste_buffer()
        if target is None:
            return
        packet_id, buffer = target
        if buffer.get_has_selection():
            buffer.delete_selection(True, True)
        buffer.insert_at_cursor(new_text)
        self._save_text(packet_id)
        self.app.status.set_text("已粘贴媒体并复制为独立媒体")

    def _on_paste_texture(self, clipboard: Gdk.Clipboard, result, _data=None) -> None:
        try:
            texture = clipboard.read_texture_finish(result)
        except GLib.Error:
            return
        if texture is None:
            return
        try:
            data = bytes(texture.save_to_png_bytes().get_data())
        except Exception as exc:
            self.app._error(f"读取剪贴板图片失败：{exc}")
            return
        self._append_media(data, "image/png")

    def _on_paste_file_list(self, clipboard: Gdk.Clipboard, result, _data=None) -> None:
        try:
            value = clipboard.read_value_finish(result)
        except GLib.Error:
            return
        if isinstance(value, Gdk.FileList):
            for file in value.get_files():
                self._append_gio_file(file)

    def _on_paste_uri_list(self, clipboard: Gdk.Clipboard, result, _data=None) -> None:
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            return
        for line in (text or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            file = Gio.File.new_for_uri(line)
            if file is not None:
                self._append_gio_file(file)

    # -- 选中/定位（保留给 Vim 与测试） -------------------------------
    def _select_packet(self, packet_id: int | None) -> None:
        if packet_id is None:
            return
        block = self._blocks.get(packet_id)
        if block is None:
            return
        self._selected_id = packet_id
        self._current_page = block
        pair = self._text_editors.get(packet_id)
        if pair is not None:
            self._source_buffer, self._source_view = pair
            self._text_packet_id = packet_id
            self._vim = self._vim_engines.get(packet_id)
            self._vim_status = self._vim_statuses.get(packet_id)
        else:
            self._source_buffer = None
            self._source_view = None
            self._text_packet_id = None
            self._vim = None
            self._vim_status = None
        GLib.idle_add(self._scroll_to, block)

    def _scroll_to(self, block: Gtk.Widget) -> bool:
        try:
            adjustment = self.doc_scroller.get_vadjustment()
            allocation = block.get_allocation()
            adjustment.set_value(max(0, allocation.y - 8))
        except Exception:
            pass
        return False

    def _packet(self, packet_id: int) -> multae.PacketInfo | None:
        if self.reader is None:
            return None
        return next((p for p in self.reader.packets if p.packet_id == packet_id), None)

    def _original_text(self, packet: multae.PacketInfo) -> str:
        assert self.reader is not None
        data = self.reader.read_packet(packet.packet_id)
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return data.decode("utf-8", "replace")

    # -- 保存 / 重载 / 外部编辑 --------------------------------------
    def _save_text(self, packet_id: int | None = None) -> None:
        if packet_id is None:
            packet_id = self._text_packet_id or self._selected_id
        if packet_id is None:
            return
        pair = self._text_editors.get(packet_id)
        packet = self._packet(packet_id)
        if pair is None or packet is None:
            return
        buffer, _view = pair
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        try:
            multae.replace_packet(self.path, packet_id, data=text.encode("utf-8"))
        except Exception as exc:
            self.app._error(f"保存 packet 失败：{exc}")
            return
        self._drafts.pop(packet_id, None)
        self._pending_external = None
        self._reload_after_write(packet_id)
        self.app.status.set_text("已保存正文")

    def _reload_text_packet(self, packet_id: int | None = None, force: bool = False) -> None:
        if packet_id is None:
            packet_id = self._text_packet_id
        if packet_id is None:
            return
        if self._drafts.get(packet_id) is not None and not force:
            self.app.status.set_text("有未保存修改；用 :e! 放弃并重新加载")
            return
        self._drafts.pop(packet_id, None)
        self._pending_external = None
        self._reload_after_write(packet_id)

    def _reload_after_write(self, packet_id: int) -> None:
        self._load_reader()
        self._select_packet(packet_id)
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

    def reload_if_changed(self, *, force: bool = False) -> bool:
        """打开已存在的标签页时，从磁盘重载。

        默认只在 mtime 变化时重载；``force=True`` 用于“再次点击同一文件”，
        保证旧标签页的预览/编辑器状态不会继续显示。
        如果当前有未保存修改，不能静默丢弃；返回 False 并保留现状。
        """
        try:
            mtime = self.path.stat().st_mtime_ns
        except OSError:
            self.app.status.set_text("文件已不存在，保留当前标签页")
            return False
        if not force and mtime == self._loaded_mtime_ns:
            return False
        if self.dirty:
            self.app.status.set_text("文件已在外部修改，当前标签页有未保存修改")
            return False
        self._reload_from_disk_now()
        return True

    def _reload_from_disk_now(self) -> None:
        try:
            self._drafts.clear()
            self._load_reader()
        except Exception as exc:
            self.app._error(f"重新载入失败：{exc}")
            return
        self._update_dirty()
        self.app.status.set_text("已重新载入")

    def _open_external_selected(self) -> None:
        if self._selected_id is None or self.reader is None:
            return
        packet = self._packet(self._selected_id)
        if packet is not None:
            self._open_packet_external(packet)

    def _open_packet_external(self, packet: multae.PacketInfo) -> None:
        if self.reader is None:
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
        apply_button = self._apply_buttons.get(packet.packet_id)
        if apply_button is not None:
            apply_button.set_sensitive(True)
        self.app._open_external(target, fmt)
        self.app.status.set_text(f"已导出{self._media_title(packet.packet_id)}")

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
        self._drafts.pop(packet_id, None)
        self._reload_after_write(packet_id)
        self.app.status.set_text(f"已应用外部修改到{self._media_title(packet_id)}")

    # -- 预览交互 -----------------------------------------------------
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

    def _on_multae_message(self, _manager, value) -> None:
        try:
            payload = json.loads(value.to_string())
        except Exception:
            return
        if not isinstance(payload, dict):
            return
        action = payload.get("type")
        if action == "resize":
            self._update_embed_metadata(
                int(payload.get("id", 0)), width=int(payload.get("width", 0))
            )
        elif action == "align":
            self._update_embed_metadata(
                int(payload.get("id", 0)), align=str(payload.get("align", ""))
            )
        elif action == "delete":
            self._delete_embed_any(int(payload.get("id", 0)))
        elif action == "reorder":
            self._reorder_embed_tokens(
                int(payload.get("from", 0)), int(payload.get("to", 0))
            )

    def _update_embed_metadata(
        self, media_id: int, *, width: int | None = None, align: str | None = None
    ) -> None:
        if not media_id:
            return
        for packet_id, (buffer, _view) in list(self._text_editors.items()):
            text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
            for match in _EMBED_RE.finditer(text):
                if int(match.group(1)) != media_id:
                    continue
                options: dict[str, str] = {}
                for part in (match.group(2) or "").split("|"):
                    if "=" in part:
                        key, val = part.split("=", 1)
                        if key.strip():
                            options[key.strip()] = val.strip()
                if width is not None:
                    options["w"] = str(max(80, min(1600, width)))
                if align in ("left", "center", "right"):
                    options["align"] = align
                suffix = "|" + "|".join(f"{k}={v}" for k, v in options.items())
                token = "{{multae:" + str(media_id) + suffix + "}}"
                new_text = text[: match.start()] + token + text[match.end() :]
                if new_text == text:
                    return
                buffer.set_text(new_text)
                self._save_text(packet_id)
                return
        self.app.status.set_text("找不到媒体的锚点")

    def _delete_embed_any(self, media_id: int) -> None:
        self._remove_embed(media_id)

    def _reorder_embed_tokens(self, source_id: int, target_id: int) -> None:
        if not source_id or not target_id or source_id == target_id:
            return
        for packet_id, (buffer, _view) in list(self._text_editors.items()):
            text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
            matches = list(_EMBED_RE.finditer(text))
            ids = [int(match.group(1)) for match in matches]
            if source_id not in ids or target_id not in ids:
                continue
            tokens = [match.group(0) for match in matches]
            source_pos = ids.index(source_id)
            target_pos = ids.index(target_id)
            token = tokens.pop(source_pos)
            if source_pos < target_pos:
                target_pos -= 1
            tokens.insert(target_pos, token)
            parts: list[str] = []
            last = 0
            for match, new_token in zip(matches, tokens):
                parts.append(text[last : match.start()])
                parts.append(new_token)
                last = match.end()
            parts.append(text[last:])
            buffer.set_text("".join(parts))
            self._save_text(packet_id)
            self.app.status.set_text("已调整媒体顺序")
            return
        self.app.status.set_text("媒体锚点不在同一个文本 packet 中")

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

    def _open_embed_uri(self, uri: str) -> bool:
        if not uri.startswith("multae-external:"):
            return False
        try:
            packet_id = int(uri.split(":", 1)[1])
        except ValueError:
            return False
        packet = self._packet(packet_id)
        if packet is not None:
            self._open_packet_external(packet)
        return True

    def _on_open_link(self, _manager, value) -> None:
        try:
            uri = value.to_string()
        except Exception:
            return
        if self._open_embed_uri(uri):
            return
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception:
            self.app.status.set_text(f"无法打开链接：{uri}")

    def _on_decide_policy(self, _view, decision, decision_type, *_args) -> bool:
        if decision_type == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri() if action else ""
            if uri and self._open_embed_uri(uri):
                decision.ignore()
                return True
            if uri and not uri.startswith("about:"):
                decision.ignore()
                try:
                    Gio.AppInfo.launch_default_for_uri(uri, None)
                except Exception:
                    pass
                return True
        return False

    # -- 公共辅助 -----------------------------------------------------
    def _packet_header(self, packet: multae.PacketInfo, fmt: str, role: str) -> Gtk.Box:
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.add_css_class("multae-packet-head")
        if _is_text(fmt):
            header_text = "正文" if role == "body" else f"正文 · {_role_label(role)}"
        else:
            header_text = f"{_kind_label(fmt)} · {_role_label(role)}"
        title = Gtk.Label(label=header_text, xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        meta = Gtk.Label(label=f"{fmt} · {_human_size(packet.length)}", xalign=1)
        meta.add_css_class("multae-sub")
        meta.set_ellipsize(Pango.EllipsizeMode.END)
        head.append(meta)
        return head

    @staticmethod
    def _dim(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("dim-label")
        label.set_wrap(True)
        return label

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
        self.dirty = dirty
        self._notify_title()

    def _notify_title(self) -> None:
        if self.on_title_changed is not None:
            self.on_title_changed(self.tab_title())

    def tab_title(self) -> str:
        return f"{self.path.name} ●" if self.dirty else self.path.name

    def _update_vim_status(self, packet_id: int) -> None:
        vim = self._vim_engines.get(packet_id)
        label = self._vim_statuses.get(packet_id)
        if vim is not None and label is not None:
            label.set_text(vim.status_text())

    def _force_close(self) -> None:
        close = getattr(self.app, "_force_close_multae", None)
        if close is not None:
            close(self.path)

    def _request_close(self) -> None:
        close = getattr(self.app, "_request_close_multae", None)
        if close is not None:
            close(self.path)

    def _dispose_media_players(self) -> None:
        for video, controls, _media in self._media_players:
            try:
                controls.set_media_stream(None)
            except Exception:
                pass
            try:
                video.set_media_stream(None)
            except Exception:
                pass
        self._media_players.clear()

    def _on_destroy(self, _widget) -> None:
        self._dispose_media_players()
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        for timer in self._preview_timers.values():
            GLib.source_remove(timer)
        self._preview_timers.clear()
        try:
            for child in self._tmpdir.iterdir():
                child.unlink(missing_ok=True)
            self._tmpdir.rmdir()
        except Exception:
            pass
