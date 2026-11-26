"""内置 ``.multae`` 编辑标签页。

磁盘上只有顺序的 TEXT/MEDIA packet。界面把整个文档呈现为一个正文编辑区：
媒体在正文里显示为可见的 ``{{multae:N}}`` token，下方资源池保存本会话的
媒体。``N`` 只是会话编号，保存时按正文中第一次出现的顺序重新编号。
"""

from __future__ import annotations

import hashlib
import http.server
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import threading
import urllib.parse
from dataclasses import dataclass, replace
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
from .markdown_render import BodyCache, has_math, render_body, render_document  # noqa: E402
from .vim import VimEngine  # noqa: E402

_CSS_INSTALLED = False
_CSS = """
.multae-toolbar { border-bottom: 1px solid alpha(currentColor, 0.16); }
.multae-title { font-weight: 700; font-size: 1.05em; }
.multae-sub { opacity: 0.65; font-size: 0.9em; }
.multae-panel { padding: 0; }
.multae-editor-head { padding: 7px 10px 4px 10px; }
.multae-hint { opacity: 0.66; font-size: 0.88em; }
.multae-pool { border-top: 1px solid alpha(currentColor, 0.14); padding: 6px 8px; }
.multae-pool-items { padding: 2px; }
.multae-pool-card { border: 1px solid alpha(currentColor, 0.14); border-radius: 9px; padding: 4px; margin: 2px; }
.multae-pool-card:hover { background: alpha(currentColor, 0.06); }
.multae-pool-insert { padding: 4px; border-radius: 7px; }
.multae-pool-thumb { border-radius: 5px; }
.multae-pool-title { font-weight: 600; font-size: 0.9em; }
.multae-pool-meta { opacity: 0.6; font-size: 0.8em; }
.multae-pool-id { color: #1b6b32; font-family: monospace; font-weight: 700; }
.multae-pool-remove { min-width: 22px; min-height: 22px; padding: 0; }
.multae-pool-backup { min-width: 34px; min-height: 22px; padding: 0 4px; font-size: 0.78em; }
.multae-token-valid { color: #176b32; font-weight: 700; }
.multae-token-invalid { color: #b3261e; font-weight: 700; }
.multae-recent { background-color: rgba(126, 190, 255, 0.30); }
.multae-vim-status { border-top: 1px solid alpha(currentColor, 0.14); padding: 4px 6px; font-family: monospace; font-size: 0.92em; }
.multae-busy { background: alpha(@theme_bg_color, 0.78); }
.multae-busy-card { background: @theme_bg_color; border-radius: 12px; padding: 18px 26px; box-shadow: 0 2px 12px alpha(black, 0.22); }
.multae-busy-title { font-weight: 700; font-size: 1.05em; }
.multae-busy-detail { opacity: 0.65; font-size: 0.9em; }
"""

_TOKEN_RE = re.compile(r"\{\{multae:(\d+)(?:\|([^{}]*))?\}\}")
_CATEGORY_REF_RE = re.compile(r"\{\{category:(\d+)\}\}")
_BUSY_MEDIA_BYTES = 512 * 1024
_SAVE_BUSY_BYTES = 512 * 1024
_BUSY_TEXTURE_PIXELS = 4_000_000
_LAZY_MEDIA_BYTES = 32 * 1024 * 1024
_HTTP_CHUNK = 256 * 1024
_PROXY_MIN_BYTES = 64 * 1024 * 1024
_PROXY_HEIGHT = 720
_PROXY_FPS = 30
_PROXY_CACHE_DIR = Path(
    os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
) / "category" / "multae-proxies"
_MEDIA_PREFIXES = {
    "image": ("image/",),
    "video": ("video/",),
    "audio": ("audio/",),
}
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


def _is_text(fmt: str) -> bool:
    return fmt.startswith("text/") or fmt in _TEXT_EXTRA


def _is_markdown(fmt: str) -> bool:
    return fmt in ("text/markdown", "text/x-markdown")


def _kind(mime: str) -> str:
    if mime.startswith("image/"):
        return "image"
    if mime.startswith("video/"):
        return "video"
    if mime.startswith("audio/"):
        return "audio"
    return "file"


def _kind_label(mime: str) -> str:
    return {
        "image": "图片",
        "video": "视频",
        "audio": "音频",
        "file": "文件",
    }[_kind(mime)]


def _suffix_for(fmt: str, fallback: str = ".bin") -> str:
    suffix = mimetypes.guess_extension(fmt or "", strict=False)
    return suffix or {
        "text/markdown": ".md",
        "image/jpeg": ".jpg",
        "image/svg+xml": ".svg",
        "video/mp4": ".mp4",
        "audio/mpeg": ".mp3",
    }.get(fmt, fallback)


def _human_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "K", "M", "G"):
        if size < 1024 or unit == "G":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


def _meta_options(meta: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (meta or "").split("|"):
        if "=" in part:
            key, value = part.split("=", 1)
            if key.strip():
                out[key.strip()] = value.strip()
    return out


def _options_meta(options: dict[str, str]) -> str:
    return "|".join(f"{key}={value}" for key, value in options.items() if value)


@dataclass
class _MediaSource:
    """A slice of an open file descriptor (video/audio/large attachment).

    The fd is duplicated for every pool item, so replacing the .multae file
    on save does not invalidate a lazily opened video.  ``os.pread`` keeps
    reads stateless and allows the preview server to serve arbitrary ranges
    without loading the whole payload into Python memory.
    """

    fd: int
    offset: int
    length: int

    def __post_init__(self) -> None:
        if self.fd < 0 or self.offset < 0 or self.length < 0:
            raise ValueError("invalid media slice")

    def read(self, start: int, count: int) -> bytes:
        if self.fd < 0:
            raise OSError("media source is closed")
        if start < 0 or count < 0 or start + count > self.length:
            raise OSError("media slice range is out of bounds")
        return os.pread(self.fd, count, self.offset + start)

    def close(self) -> None:
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1


@dataclass
class _PoolItem:
    media_id: int
    data: bytes | None
    mime: str
    title: str = ""
    role: str = "cover"
    meta: str = ""
    source: _MediaSource | None = None
    proxy_path: Path | None = None
    proxy_key: str = ""
    proxy_legacy_key: str = ""
    backup: bool = False

    @property
    def kind(self) -> str:
        return _kind(self.mime)

    @property
    def display_title(self) -> str:
        return self.title or _kind_label(self.mime)

    @property
    def size(self) -> int:
        if self.data is not None:
            return len(self.data)
        return self.source.length if self.source is not None else 0

    @property
    def is_lazy(self) -> bool:
        return self.source is not None

    def close(self) -> None:
        if self.source is not None:
            self.source.close()
            self.source = None


@dataclass
class _CategoryItem:
    """A category.file reference kept in the session reference pool.

    Unlike a media item this carries no bytes: the .multae body stores only
    ``{{category:id}}`` and the referenced file stays outside the container.
    """

    file_id: int
    title: str
    mime: str
    size: int
    backup: bool = False

    @property
    def display_title(self) -> str:
        return self.title or f"文件 #{self.file_id}"

    @property
    def meta_text(self) -> str:
        kind = self.mime or "文件"
        return f"{kind} · {_human_size(self.size)}"


class _MediaRangeHandler(http.server.BaseHTTPRequestHandler):
    """Serve one .multae media packet over HTTP with byte ranges.

    WebKit's media backend (GStreamer) uses range requests to seek and to
    read ahead.  A missing Range header gets a normal 200 response whose body
    is streamed with backpressure; explicit ``bytes=N-`` requests are served
    to the end because GStreamer treats a shortened 206 as EOF.  No payload is
    cached here; each request reads the requested slice directly from the
    packet's file descriptor.
    """

    protocol_version = "HTTP/1.0"

    def log_message(self, _format: str, *args) -> None:  # noqa: A003
        return

    def do_HEAD(self) -> None:  # noqa: N802
        self._serve(head=True)

    def do_GET(self) -> None:  # noqa: N802
        self._serve(head=False)

    @staticmethod
    def _parse_range(raw: str | None, total: int) -> tuple[int, int, bool] | None:
        if not raw:
            return 0, total - 1, False
        if not raw.startswith("bytes="):
            return None
        spec = raw[6:].split(",", 1)[0].strip()
        if "-" not in spec:
            return None
        left, right = spec.split("-", 1)
        try:
            if left:
                start = int(left)
                end = int(right) if right else total - 1
            else:
                suffix = int(right)
                if suffix <= 0:
                    return None
                start = max(0, total - suffix)
                end = total - 1
        except ValueError:
            return None
        if start < 0 or start >= total or end < start:
            return None
        return start, min(end, total - 1), True

    def _serve(self, *, head: bool) -> None:
        view = getattr(self.server, "view", None)
        if view is None:
            self.send_error(404)
            return
        path = urllib.parse.urlsplit(self.path).path
        media_prefix = f"/media/{view._media_token}/"
        proxy_prefix = f"/proxy/{view._media_token}/"
        use_proxy = path.startswith(proxy_prefix)
        prefix = proxy_prefix if use_proxy else media_prefix
        if not path.startswith(prefix):
            self.send_error(404)
            return
        try:
            media_id = int(path[len(prefix):])
        except ValueError:
            self.send_error(404)
            return
        item = view._pool.get(media_id)
        if item is None:
            self.send_error(404)
            return
        if use_proxy:
            proxy = item.proxy_path
            try:
                total = proxy.stat().st_size if proxy is not None else 0
            except OSError:
                total = 0
        else:
            total = item.size
        if total <= 0:
            self.send_error(404)
            return
        parsed = self._parse_range(self.headers.get("Range"), total)
        if parsed is None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{total}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start, end, partial = parsed
        length = end - start + 1
        self.send_response(206 if partial else 200)
        self.send_header(
            "Content-Type",
            "video/mp4" if use_proxy else (item.mime or "application/octet-stream"),
        )
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if head:
            return
        try:
            self._write_body(item, start, length, use_proxy=use_proxy)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _write_body(
        self, item: _PoolItem, start: int, length: int, *, use_proxy: bool = False
    ) -> None:
        position = start
        remaining = length
        proxy_handle = None
        try:
            if use_proxy:
                proxy = item.proxy_path
                if proxy is None:
                    return
                proxy_handle = proxy.open("rb")
                proxy_handle.seek(position)
            while remaining > 0:
                count = min(_HTTP_CHUNK, remaining)
                if use_proxy:
                    chunk = proxy_handle.read(count) if proxy_handle else b""
                elif item.data is not None:
                    chunk = memoryview(item.data)[position:position + count]
                elif item.source is not None:
                    chunk = item.source.read(position, count)
                else:
                    return
                if not chunk:
                    return
                self.wfile.write(chunk)
                position += len(chunk)
                remaining -= len(chunk)
        finally:
            if proxy_handle is not None:
                proxy_handle.close()


class _MediaHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, view: "MultaeView") -> None:
        super().__init__(("127.0.0.1", 0), _MediaRangeHandler)
        self.view = view


class MultaeView(Gtk.Box):
    """One ``.multae`` document: one body editor plus its media pool."""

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
        self._file_id: int | None = None
        try:
            self._file_id = app.file_id_for_path(self.path)
        except Exception:
            self._file_id = None
        self.reader: multae.MultaeReader | None = None
        self.dirty = False
        self._pool: dict[int, _PoolItem] = {}
        self._category_pool: dict[int, _CategoryItem] = {}
        self._next_media_id = 1
        self._media_token = secrets.token_urlsafe(18)
        self._httpd: _MediaHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        try:
            self._httpd = _MediaHTTPServer(self)
            self._http_thread = threading.Thread(
                target=self._httpd.serve_forever, daemon=True
            )
            self._http_thread.start()
        except OSError:
            self._httpd = None
            self._http_thread = None
        self._saved_text = ""
        self._saved_pool_sig: tuple = ()
        self._body_format = "text/markdown"
        self._loading = False
        self._saving = False
        self._busy = False
        self._busy_overlay: Gtk.Box | None = None
        self._busy_spinner: Gtk.Spinner | None = None
        self._busy_label: Gtk.Label | None = None
        self._busy_detail: Gtk.Label | None = None
        self._file_queue: list[Path] = []
        self._file_worker_active = False
        self._save_worker_active = False
        self._proxy_jobs: dict[int, subprocess.Popen] = {}
        self._proxy_label: Gtk.Label | None = None
        self._proxy_spinner: Gtk.Spinner | None = None
        self._destroyed = False
        self._loaded_mtime_ns: int | None = None
        self._error_text = ""
        self._tmpdir = Path(tempfile.mkdtemp(prefix="category-multae-"))
        self._auto_preview = False
        try:
            self._auto_preview = bool(
                self.app.config.data.get("multae", {}).get("auto_preview", False)
            )
        except Exception:
            pass
        self._preview_stale = False
        self._preview_timer: int | None = None
        self._preview_text = ""
        self._preview: WebKit.WebView | None = None
        self._preview_pending: WebKit.WebView | None = None
        self._preview_ready = False
        self._preview_has_math = False
        self._preview_generation = 0
        self._body_cache = BodyCache()
        self._web_context = WebKit.WebContext()
        self._web_context.register_uri_scheme("multae-media", self._on_media_uri)
        self._preview_container: Gtk.Overlay | None = None
        self._paned: Gtk.Paned | None = None
        self._editor_panel: Gtk.Widget | None = None
        self._preview_panel: Gtk.Widget | None = None
        self._expand_button: Gtk.Button | None = None
        self._editor_expanded = False
        self._split_position = 380
        self._recent_tag: Gtk.TextTag | None = None
        self._recent_generation = 0
        self._recent_marks: list[tuple[Gtk.TextMark, Gtk.TextMark]] = []
        self._recent_count = 5
        self._recent_persistent = False
        try:
            recent = self.app.config.data.get("multae", {})
            self._recent_count = max(
                0, min(50, int(recent.get("recent_highlight_count", 5)))
            )
            self._recent_persistent = recent.get("recent_highlight_mode") == "persistent"
        except Exception:
            pass
        self._vim: VimEngine | None = None
        self._vim_status: Gtk.Label | None = None
        self._monitor: Gio.FileMonitor | None = None
        self._monitor_timer: int | None = None
        self._format_label: Gtk.Label | None = None
        self._save_button: Gtk.Button | None = None
        self._refresh_button: Gtk.Button | None = None
        self._history_button: Gtk.Button | None = None
        self._history_popover: Gtk.Popover | None = None
        self._auto_check: Gtk.CheckButton | None = None
        self._preview_hint: Gtk.Label | None = None
        self._pool_box: Gtk.Box | None = None
        self._backup_box: Gtk.Box | None = None
        self._pool_refs: tuple[int, ...] = ()
        self._category_refs: tuple[int, ...] = ()
        self._status: Gtk.Label | None = None
        self._text_view: GtkSource.View | None = None
        self._source_buffer: GtkSource.Buffer | None = None

        if self.path.is_file() and self.path.stat().st_size == 0:
            try:
                multae.write_v1_document(self.path, "", [], allow_empty=True)
            except Exception:
                pass

        self._content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._content.set_hexpand(True)
        self._content.set_vexpand(True)
        self._view_overlay = Gtk.Overlay()
        self._view_overlay.set_hexpand(True)
        self._view_overlay.set_vexpand(True)
        self._view_overlay.set_child(self._content)
        self.append(self._view_overlay)
        self._build_toolbar()
        self._build_body()
        self._build_busy_overlay()
        self._load_reader()
        self._watch_file()
        self.connect("destroy", self._on_destroy)

    # -- construction -------------------------------------------------
    def _build_toolbar(self) -> None:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bar.add_css_class("multae-toolbar")
        bar.set_margin_start(8)
        bar.set_margin_end(8)
        bar.set_margin_top(6)
        bar.set_margin_bottom(6)
        verify = Gtk.Button(label="校验")
        verify.connect("clicked", lambda _b: self._verify())
        bar.append(verify)
        reload_btn = Gtk.Button(label="重新载入")
        reload_btn.connect("clicked", lambda _b: self.reload_if_changed(force=True))
        bar.append(reload_btn)
        self._history_button = Gtk.Button(label="历史")
        self._history_button.set_tooltip_text("查看并恢复保存前的 .multae 快照")
        self._history_button.connect("clicked", lambda _b: self._show_history())
        bar.append(self._history_button)
        self._auto_check = Gtk.CheckButton(label="自动预览")
        self._auto_check.set_active(self._auto_preview)
        self._auto_check.set_tooltip_text(
            "关闭时编辑只更新草稿；点击“刷新预览”或保存后再渲染"
        )
        self._auto_check.connect("toggled", self._on_auto_preview_toggled)
        bar.append(self._auto_check)
        self._refresh_button = Gtk.Button(label="刷新预览")
        self._refresh_button.connect("clicked", lambda _b: self._refresh_all_previews())
        bar.append(self._refresh_button)
        self._proxy_spinner = Gtk.Spinner()
        self._proxy_spinner.set_visible(False)
        bar.append(self._proxy_spinner)
        self._proxy_label = Gtk.Label(label="")
        self._proxy_label.add_css_class("multae-sub")
        self._proxy_label.set_visible(False)
        bar.append(self._proxy_label)
        self._status = Gtk.Label(xalign=1)
        self._status.add_css_class("multae-sub")
        self._status.set_hexpand(True)
        self._status.set_ellipsize(Pango.EllipsizeMode.END)
        bar.append(self._status)
        self._expand_button = Gtk.Button(label="展开编辑")
        self._expand_button.set_tooltip_text("显示正文编辑区")
        self._expand_button.connect(
            "clicked", lambda _b: self._toggle_editor_expanded()
        )
        bar.append(self._expand_button)
        self._save_button = Gtk.Button(label="保存")
        self._save_button.add_css_class("suggested-action")
        self._save_button.connect("clicked", lambda _b: self._save_text())
        bar.append(self._save_button)
        self._content.append(bar)

    def _build_body(self) -> None:
        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_wide_handle(True)
        paned.set_vexpand(True)
        paned.set_resize_start_child(True)
        paned.set_resize_end_child(False)
        self._editor_panel = self._build_editor_panel()
        self._preview_panel = self._build_preview_panel()
        paned.set_start_child(self._editor_panel)
        paned.set_end_child(self._preview_panel)
        paned.set_position(380)
        self._paned = paned
        # Reading is the common case for .multae: start with the editor
        # folded away and let the reader reveal it with the toolbar button.
        self._editor_panel.set_visible(False)
        self._content.append(paned)
        self._content.append(self._build_pool_panel())
        self._vim_status = Gtk.Label(label="-- NORMAL --", xalign=0)
        self._vim_status.add_css_class("multae-vim-status")
        self._vim_status.set_selectable(True)
        self._vim_status.set_visible(False)
        self._content.append(self._vim_status)
        if getattr(self.app.config, "vim_mode", False):
            # The editor starts folded, so the mode bar starts hidden too.
            self._vim_status.set_visible(False)
        self._update_vim_status()

    def _build_editor_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        panel.add_css_class("multae-panel")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        head.add_css_class("multae-editor-head")
        title = Gtk.Label(label="正文", xalign=0)
        title.add_css_class("multae-title")
        head.append(title)
        self._format_label = Gtk.Label(xalign=1)
        self._format_label.add_css_class("multae-sub")
        self._format_label.set_hexpand(True)
        head.append(self._format_label)
        panel.append(head)
        hint = Gtk.Label(
            label="Ctrl+S 保存；在正文中输入 {{multae:N}}，或点击下方资源池插入",
            xalign=0,
        )
        hint.add_css_class("multae-hint")
        hint.set_margin_start(10)
        hint.set_margin_end(10)
        hint.set_margin_bottom(4)
        panel.append(hint)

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
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(view)
        scroller.set_vexpand(True)
        scroller.set_min_content_width(360)
        panel.append(scroller)

        buffer.connect("changed", self._on_body_changed)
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
            )
            self._update_vim_status()
        return panel

    def _toggle_editor_expanded(self) -> None:
        """Show the editor beside the preview, or fold it away."""
        if self._paned is None or self._editor_panel is None:
            return
        expanded = not self._editor_expanded
        if expanded:
            self._editor_panel.set_visible(True)
            if self._split_position > 0:
                self._paned.set_position(self._split_position)
            if self._expand_button is not None:
                self._expand_button.set_label("收起编辑")
                self._expand_button.set_tooltip_text("隐藏正文编辑区")
        else:
            position = self._paned.get_position()
            if position > 0:
                self._split_position = position
            self._editor_panel.set_visible(False)
            if self._expand_button is not None:
                self._expand_button.set_label("展开编辑")
                self._expand_button.set_tooltip_text("显示正文编辑区")
        self._editor_expanded = expanded
        if getattr(self.app.config, "vim_mode", False):
            self._vim_status.set_visible(expanded)
        if expanded and self._text_view is not None:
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
        self._preview = self._make_preview()
        self._preview.connect("load-changed", self._on_initial_preview_loaded)
        self._preview_container.add_overlay(self._preview)
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self._preview_container)
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        scroller.set_min_content_width(320)
        panel.append(scroller)
        return panel

    def _build_pool_panel(self) -> Gtk.Widget:
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        panel.add_css_class("multae-pool")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        label = Gtk.Label(label="资源池", xalign=0)
        label.add_css_class("multae-title")
        head.append(label)
        head.append(self._dim("点击媒体插入 token"))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        head.append(spacer)
        for kind, text in (("image", "+ 图片"), ("video", "+ 视频"), ("file", "+ 文件")):
            button = Gtk.Button(label=text)
            button.connect("clicked", lambda _b, k=kind: self._choose_media(k))
            head.append(button)
        panel.append(head)
        self._pool_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._pool_box.add_css_class("multae-pool-items")
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroller.set_child(self._pool_box)
        scroller.set_min_content_height(92)
        panel.append(scroller)

        backup_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        backup_head.add_css_class("multae-editor-head")
        backup_label = Gtk.Label(label="备用资源池", xalign=0)
        backup_label.add_css_class("multae-title")
        backup_head.append(backup_label)
        backup_head.append(
            self._dim("手动移入；仅本次会话有效，不写入 .multae")
        )
        panel.append(backup_head)
        self._backup_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self._backup_box.add_css_class("multae-pool-items")
        backup_scroller = Gtk.ScrolledWindow()
        backup_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        backup_scroller.set_child(self._backup_box)
        backup_scroller.set_min_content_height(76)
        panel.append(backup_scroller)
        return panel

    @staticmethod
    def _dim(text: str) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0)
        label.add_css_class("multae-sub")
        return label

    # -- loading overlay ----------------------------------------------
    def _build_busy_overlay(self) -> None:
        overlay = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        overlay.add_css_class("multae-busy")
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)
        overlay.set_can_target(True)
        top = Gtk.Box()
        top.set_vexpand(True)
        overlay.append(top)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("multae-busy-card")
        card.set_halign(Gtk.Align.CENTER)
        spinner = Gtk.Spinner()
        spinner.set_size_request(34, 34)
        spinner.set_halign(Gtk.Align.CENTER)
        card.append(spinner)
        title = Gtk.Label(label="加载中…", xalign=0.5)
        title.add_css_class("multae-busy-title")
        card.append(title)
        detail = Gtk.Label(label="正在读取大体积媒体，请稍候", xalign=0.5)
        detail.add_css_class("multae-busy-detail")
        card.append(detail)
        overlay.append(card)
        bottom = Gtk.Box()
        bottom.set_vexpand(True)
        overlay.append(bottom)
        overlay.set_visible(False)
        self._view_overlay.add_overlay(overlay)
        self._busy_overlay = overlay
        self._busy_spinner = spinner
        self._busy_label = title
        self._busy_detail = detail

    def _begin_busy(self, message: str) -> None:
        if self._busy:
            if self._busy_label is not None:
                self._busy_label.set_text(message)
            return
        self._busy = True
        if self._busy_label is not None:
            self._busy_label.set_text(message)
        if self._busy_detail is not None:
            self._busy_detail.set_text("大体积数据处理中，标签页已暂时锁定")
        if self._busy_overlay is not None:
            self._busy_overlay.set_visible(True)
        if self._busy_spinner is not None:
            self._busy_spinner.start()
        if self._content is not None:
            self._content.set_sensitive(False)

    def _end_busy(self) -> None:
        if self._destroyed:
            return
        if self._file_worker_active or self._save_worker_active:
            return
        if self._file_queue:
            self._start_next_file_job()
            return
        self._busy = False
        if self._busy_spinner is not None:
            self._busy_spinner.stop()
        if self._busy_overlay is not None:
            self._busy_overlay.set_visible(False)
        if self._content is not None:
            self._content.set_sensitive(True)

    # -- document -----------------------------------------------------
    def _dispose_pool(self) -> None:
        for item in self._pool.values():
            item.close()
        self._pool = {}
        self._category_pool = {}
        self._category_refs = ()

    def _load_reader(self) -> None:
        self._dispose_pool()
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        try:
            reader = multae.MultaeReader(self.path)
        except Exception as exc:
            self._error_text = str(exc)
            self._set_status(f"无法读取：{exc}")
            return
        self.reader = reader
        self._error_text = ""
        try:
            is_v1 = getattr(reader, "version", 0) == multae.VERSION_V1
            text_packets = []
            media_packets = []
            for packet in reader.packets:
                fmt = reader.format_of(packet)
                if is_v1:
                    # Wire v1 stores the single body as packet 1.  A text/*
                    # attachment is a MEDIA packet, not part of the body.
                    is_body = packet.packet_id == 1
                else:
                    # v0 has no kind tag: a text packet is body only when it
                    # is not explicitly an attachment/media role.
                    role = reader.role_of(packet)
                    is_body = _is_text(fmt) and role not in ("attachment", "media")
                (text_packets if is_body else media_packets).append(packet)
            parts: list[str] = []
            for packet in text_packets:
                parts.append(reader.read_packet(packet.packet_id).decode("utf-8"))
            raw_text = "".join(parts)
            if text_packets:
                self._body_format = reader.format_of(text_packets[0])
            else:
                self._body_format = "text/markdown"
            old_to_item: dict[int, _PoolItem] = {}
            v1_media = tuple(getattr(reader, "_v1_media", ()))
            for packet in media_packets:
                mime = reader.format_of(packet)
                title = ""
                role = reader.role_of(packet)
                meta = ""
                if getattr(reader, "version", 0) == multae.VERSION_V1:
                    record = v1_media[packet.packet_id - 2] if packet.packet_id >= 2 else None
                    if record is not None:
                        title = record.title
                        role = record.role or role
                        meta = record.meta
                lazy = mime.startswith(("video/", "audio/")) or (
                    packet.length >= _LAZY_MEDIA_BYTES
                    and not mime.startswith("image/")
                )
                if lazy:
                    data = None
                    source = _MediaSource(
                        os.dup(reader._handle.fileno()),
                        packet.offset,
                        packet.length,
                    )
                else:
                    data = reader.read_packet(packet.packet_id)
                    source = None
                proxy_key = ""
                proxy_legacy_key = ""
                proxy_path = None
                if lazy and mime.startswith("video/"):
                    proxy_key = self._proxy_key(self.path, packet)
                    proxy_legacy_key = self._proxy_legacy_key(self.path, packet)
                item = _PoolItem(
                    0,
                    data,
                    mime,
                    title or _kind_label(mime),
                    role,
                    meta,
                    source,
                    proxy_path,
                    proxy_key,
                    proxy_legacy_key,
                )
                if lazy and mime.startswith("video/"):
                    cached = self._proxy_cached(item)
                    if cached is not None:
                        item.proxy_path = cached
                old_to_item[packet.packet_id] = item
            referenced: list[int] = []
            seen: set[int] = set()
            for match in _TOKEN_RE.finditer(raw_text):
                packet_id = int(match.group(1))
                if packet_id in old_to_item and packet_id not in seen:
                    seen.add(packet_id)
                    referenced.append(packet_id)
            order = referenced + [
                packet.packet_id
                for packet in media_packets
                if packet.packet_id not in seen
            ]
            old_to_new = {old: new for new, old in enumerate(order, 1)}
            pool: dict[int, _PoolItem] = {}
            for old, new in old_to_new.items():
                item = old_to_item[old]
                item.media_id = new
                pool[new] = item

            def repl(match: re.Match[str]) -> str:
                packet_id = int(match.group(1))
                new = old_to_new.get(packet_id)
                if new is None:
                    return match.group(0)
                item = pool[new]
                if match.group(2) and not item.meta:
                    item.meta = match.group(2)
                return "{{multae:" + str(new) + "}}"

            text = _TOKEN_RE.sub(repl, raw_text)
            self._pool = pool
            self._next_media_id = (max(pool) + 1) if pool else 1
            self._set_body_text(text)
            self._category_pool = {}
            self._category_refs = ()
            self._sync_category_pool(text)
            self._saved_text = text
            self._saved_pool_sig = self._pool_signature(main_only=True)
            self._loaded_mtime_ns = self._mtime()
            self.dirty = False
            self._rebuild_pool()
            self._refresh_highlights()
            self._update_dirty()
            self._preview_text = text
            self._preview_stale = False
            self._schedule_proxy_jobs()
            self._load_preview_html()
            extra = (
                f" · {len(self._category_pool)} 个文件引用"
                if self._category_pool
                else ""
            )
            self._set_status(
                f"{len(reader.packets)} 个 packet · {len(pool)} 个媒体{extra}"
            )
        except Exception as exc:
            self._error_text = str(exc)
            self._set_status(f"读取文档失败：{exc}")

    # -- large video proxy -------------------------------------------
    @staticmethod
    def _proxy_key(path: Path, packet) -> str:
        # The packet offset changes whenever the surrounding text changes.
        # Cache identity must survive a save, so use the content checksum and
        # length instead of the wire offset.
        digest = hashlib.sha1()
        digest.update(str(path.resolve()).encode("utf-8", "surrogateescape"))
        digest.update(f":{packet.crc32}:{packet.length}".encode())
        return digest.hexdigest()

    @staticmethod
    def _proxy_legacy_key(path: Path, packet) -> str:
        digest = hashlib.sha1()
        digest.update(str(path.resolve()).encode("utf-8", "surrogateescape"))
        digest.update(f":{packet.offset}:{packet.length}:{packet.crc32}".encode())
        return digest.hexdigest()

    @staticmethod
    def _proxy_cache_path(key: str) -> Path:
        return _PROXY_CACHE_DIR / f"{key}-{_PROXY_HEIGHT}p{_PROXY_FPS}.mp4"

    def _proxy_cached(self, item: _PoolItem) -> Path | None:
        if not item.proxy_key:
            return None
        path = self._proxy_cache_path(item.proxy_key)
        try:
            if path.is_file() and path.stat().st_size > 0:
                return path
        except OSError:
            pass
        if not item.proxy_legacy_key:
            return None
        legacy = self._proxy_cache_path(item.proxy_legacy_key)
        try:
            if not legacy.is_file() or legacy.stat().st_size <= 0:
                return None
        except OSError:
            return None
        try:
            os.link(legacy, path)
            return path
        except OSError:
            # A read-only or cross-device cache can still be used in place.
            return legacy

    def _schedule_proxy_jobs(self) -> None:
        if self._destroyed:
            return
        for item in list(self._pool.values()):
            if (
                item.kind != "video"
                or not item.is_lazy
                or item.size < _PROXY_MIN_BYTES
                or item.proxy_path is not None
                or item.media_id in self._proxy_jobs
            ):
                continue
            cached = self._proxy_cached(item)
            if cached is not None:
                item.proxy_path = cached
                continue
            self._start_proxy_job(item)

    def _start_proxy_job(self, item: _PoolItem) -> None:
        if shutil.which("ffmpeg") is None:
            return
        try:
            _PROXY_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        if not item.proxy_key:
            return
        final = self._proxy_cache_path(item.proxy_key)
        temp = final.with_name(
            f".{final.name}.{os.getpid()}-{secrets.token_hex(4)}.part"
        )
        self._proxy_jobs[item.media_id] = None  # type: ignore[assignment]
        self._set_proxy_indicator(True)
        thread = threading.Thread(
            target=self._generate_proxy,
            args=(item, final, temp),
            daemon=True,
        )
        thread.start()

    @staticmethod
    def _proxy_command(output: Path, *, hardware: bool) -> list[str]:
        base = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
        ]
        if hardware:
            base += [
                "-c:v",
                "hevc_cuvid",
                "-resize",
                f"1280x{_PROXY_HEIGHT}",
                "-i",
                "pipe:0",
                "-vf",
                f"fps={_PROXY_FPS},format=yuv420p",
                "-c:v",
                "h264_nvenc",
                "-preset",
                "p1",
                "-b:v",
                "3M",
                "-g",
                "60",
            ]
        else:
            base += [
                "-i",
                "pipe:0",
                "-vf",
                f"fps={_PROXY_FPS},scale=-2:{_PROXY_HEIGHT}:flags=lanczos,format=yuv420p",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-g",
                "60",
            ]
        base += [
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(output),
        ]
        return base

    def _run_proxy(self, item: _PoolItem, output: Path, *, hardware: bool) -> bool:
        source = item.source
        if self._destroyed or source is None or source.fd < 0:
            return False
        try:
            output.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            proc = subprocess.Popen(
                self._proxy_command(output, hardware=hardware),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError:
            return False
        self._proxy_jobs[item.media_id] = proc

        def feed() -> None:
            position = 0
            try:
                while position < source.length:
                    chunk = source.read(
                        position, min(_HTTP_CHUNK, source.length - position)
                    )
                    if not chunk or proc.stdin is None:
                        break
                    proc.stdin.write(chunk)
                    position += len(chunk)
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        code = proc.wait()
        feeder.join(timeout=2)
        if self._destroyed or code != 0:
            try:
                output.unlink(missing_ok=True)
            except OSError:
                pass
            return False
        return True

    def _generate_proxy(self, item: _PoolItem, final: Path, temp: Path) -> None:
        ok = self._run_proxy(item, temp, hardware=True)
        if not ok and not self._destroyed:
            ok = self._run_proxy(item, temp, hardware=False)
        if ok:
            try:
                os.replace(temp, final)
            except OSError:
                ok = False
        if not ok:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
        GLib.idle_add(self._proxy_finished, item.media_id, final if ok else None)

    def _proxy_finished(self, media_id: int, path: Path | None) -> bool:
        self._proxy_jobs.pop(media_id, None)
        item = self._pool.get(media_id)
        if item is None:
            self._set_proxy_indicator(bool(self._proxy_jobs))
            return False
        if path is not None and not self._destroyed:
            item.proxy_path = path
            self._body_cache.reset()
            self._set_status("已启用 720p 流畅预览")
            self._refresh_all_previews()
        elif not self._destroyed:
            self._body_cache.reset()
            self._refresh_all_previews()
            self._set_status("无法生成流畅预览，继续使用原视频")
        self._set_proxy_indicator(bool(self._proxy_jobs))
        return False

    def _set_proxy_indicator(self, active: bool) -> None:
        if self._proxy_label is not None:
            self._proxy_label.set_visible(active)
            self._proxy_label.set_text("流畅预览生成中…" if active else "")
        if self._proxy_spinner is not None:
            if active:
                self._proxy_spinner.start()
            else:
                self._proxy_spinner.stop()
            self._proxy_spinner.set_visible(active)

    def _set_body_text(self, text: str) -> None:
        if self._source_buffer is None:
            return
        self._reset_recent()
        self._loading = True
        try:
            self._source_buffer.set_text(text)
            self._source_buffer.place_cursor(self._source_buffer.get_start_iter())
        finally:
            self._loading = False
        if self._format_label is not None:
            self._format_label.set_text(
                f"{self._body_format} · {_human_size(len(text.encode('utf-8')))}"
            )

    def _mtime(self) -> int | None:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return None

    def _watch_file(self) -> None:
        try:
            monitor = Gio.File.new_for_path(str(self.path)).monitor_file(
                Gio.FileMonitorFlags.NONE, None
            )
        except Exception:
            return
        self._monitor = monitor
        monitor.connect("changed", self._on_file_changed)

    def _on_file_changed(self, *_args) -> None:
        if self._saving or self._monitor_timer is not None:
            return
        self._monitor_timer = GLib.timeout_add(250, self._reload_if_clean)

    def _reload_if_clean(self) -> bool:
        self._monitor_timer = None
        if not self.dirty:
            self.reload_if_changed()
        return False

    def reload_if_changed(self, *, force: bool = False) -> bool:
        if self._busy:
            return False
        if self.dirty:
            self._set_status("有未保存修改，未重新载入")
            return False
        mtime = self._mtime()
        if not force and mtime is not None and mtime == self._loaded_mtime_ns:
            return False
        self._load_reader()
        return True

    def _referenced_ids(self, text: str | None = None) -> list[int]:
        if text is None:
            if self._source_buffer is None:
                return []
            text = self._source_buffer.get_text(
                self._source_buffer.get_start_iter(),
                self._source_buffer.get_end_iter(),
                True,
            )
        result: list[int] = []
        seen: set[int] = set()
        for _match, media_id, suffix in self._tokens(text):
            if suffix is None and media_id in self._pool and media_id not in seen:
                seen.add(media_id)
                result.append(media_id)
        return result

    def _referenced_category_ids(self, text: str | None = None) -> list[int]:
        if text is None:
            if self._source_buffer is None:
                return []
            text = self._source_buffer.get_text(
                self._source_buffer.get_start_iter(),
                self._source_buffer.get_end_iter(),
                True,
            )
        result: list[int] = []
        seen: set[int] = set()
        for match in _CATEGORY_REF_RE.finditer(text):
            file_id = int(match.group(1))
            if file_id not in seen:
                seen.add(file_id)
                result.append(file_id)
        return result

    def _self_category_refs(self, text: str | None = None) -> list[int]:
        if self._file_id is None:
            return []
        return [
            file_id
            for file_id in self._referenced_category_ids(text)
            if file_id == self._file_id
        ]

    def _sync_category_pool(self, text: str | None = None) -> bool:
        """Keep session category references in sync with the body.

        New ``{{category:id}}`` tokens get a pool card; a token typed for an
        item parked in the backup pool promotes it back.  Removing a token
        deliberately leaves the card in place until the next save.
        """
        if text is None:
            if self._source_buffer is None:
                return False
            text = self._source_buffer.get_text(
                self._source_buffer.get_start_iter(),
                self._source_buffer.get_end_iter(),
                True,
            )
        ids = [
            file_id
            for file_id in self._referenced_category_ids(text)
            if self._file_id is None or file_id != self._file_id
        ]
        if tuple(ids) == self._category_refs and all(
            file_id in self._category_pool for file_id in ids
        ):
            return False
        refs: dict[int, tuple[str, str, int]] = {}
        if ids:
            resolver = getattr(self.app, "category_refs_for_text", None)
            if resolver is not None:
                try:
                    refs = resolver(text, exclude_file_id=self._file_id)
                except TypeError:
                    refs = resolver(text)
                except Exception:
                    refs = {}
        changed = tuple(ids) != self._category_refs
        for file_id in ids:
            ref = refs.get(file_id)
            title = ref[0] if ref is not None else f"文件 #{file_id}"
            mime = ref[1] if ref is not None else ""
            size = ref[2] if ref is not None else 0
            item = self._category_pool.get(file_id)
            if item is None:
                self._category_pool[file_id] = _CategoryItem(
                    file_id, title, mime, size
                )
                changed = True
            else:
                if item.backup:
                    item.backup = False
                    changed = True
                if (item.title, item.mime, item.size) != (title, mime, size):
                    item.title, item.mime, item.size = title, mime, size
                    changed = True
        self._category_refs = tuple(ids)
        return changed

    def _pool_signature(self, *, main_only: bool = False) -> tuple:
        ids = self._referenced_ids() if main_only else sorted(self._pool)
        return tuple(
            (
                self._pool[media_id].media_id,
                self._pool[media_id].mime,
                self._pool[media_id].title,
                self._pool[media_id].role,
                self._pool[media_id].meta,
                self._pool[media_id].size,
            )
            for media_id in ids
            if media_id in self._pool
        )

    def _on_body_changed(self, _buffer) -> None:
        if self._loading:
            return
        self._refresh_highlights()
        self._update_dirty()
        media_changed = tuple(self._referenced_ids()) != self._pool_refs
        category_changed = self._sync_category_pool()
        if media_changed or category_changed:
            self._rebuild_pool()
        self._schedule_preview()

    def _update_dirty(self) -> None:
        if self._source_buffer is None:
            return
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        self.dirty = text != self._saved_text or self._pool_signature(
            main_only=True
        ) != self._saved_pool_sig
        if self._save_button is not None:
            self._save_button.set_sensitive(self.reader is not None)
        if self.on_title_changed is not None:
            self.on_title_changed(self.tab_title())
        self._update_preview_controls()

    # -- tokens and editing -------------------------------------------
    def _tokens(self, text: str):
        for match in _TOKEN_RE.finditer(text):
            yield match, int(match.group(1)), match.group(2)

    def _token_at_offset(self, offset: int) -> tuple[int, str, bool] | None:
        if self._source_buffer is None:
            return None
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        for match, media_id, suffix in self._tokens(text):
            if match.start() <= offset < match.end():
                return media_id, match.group(0), suffix is None and media_id in self._pool
        return None

    def _refresh_highlights(self, *_args) -> None:
        if self._source_buffer is None:
            return
        buffer = self._source_buffer
        start, end = buffer.get_bounds()
        buffer.remove_tag_by_name("multae-token-valid", start, end)
        buffer.remove_tag_by_name("multae-token-invalid", start, end)
        text = buffer.get_text(start, end, True)
        for match, media_id, suffix in self._tokens(text):
            tag = (
                "multae-token-valid"
                if suffix is None and media_id in self._pool
                else "multae-token-invalid"
            )
            buffer.apply_tag_by_name(
                tag,
                buffer.get_iter_at_offset(match.start()),
                buffer.get_iter_at_offset(match.end()),
            )

    def _on_query_tooltip(self, _view, x, y, _keyboard, tooltip) -> bool:
        if self._text_view is None or self._source_buffer is None:
            return False
        location = self._text_view.get_iter_at_location(x, y)
        if isinstance(location, tuple):
            location = location[1]
        if location is None:
            return False
        found = self._token_at_offset(location.get_offset())
        if found is None:
            return False
        media_id, token, valid = found
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        if valid:
            item = self._pool[media_id]
            box.append(self._dim(f"资源 #{media_id} · {item.display_title}"))
            box.append(self._dim(f"{item.mime} · {_human_size(item.size)}"))
            if item.kind == "image":
                try:
                    picture = Gtk.Picture.new_for_paintable(
                        Gdk.Texture.new_from_bytes(GLib.Bytes.new(item.data))
                    )
                    picture.set_size_request(180, 120)
                    picture.set_can_shrink(True)
                    box.append(picture)
                except Exception:
                    pass
            elif item.kind == "video":
                box.append(self._dim("视频将在预览中内嵌播放"))
        else:
            label = Gtk.Label(label=f"非法 token：{token}（资源池中没有这个编号）", xalign=0)
            label.set_wrap(True)
            label.add_css_class("multae-token-invalid")
            box.append(label)
        tooltip.set_custom(box)
        return True

    def _on_insert_text(self, _buffer, location, text, _length) -> None:
        if self._loading or not text or self._recent_count <= 0:
            return
        start = location.get_offset()
        end = start + len(text)
        generation = self._recent_generation + 1
        self._recent_generation = generation

        def apply() -> bool:
            if (
                generation != self._recent_generation
                or self._source_buffer is None
                or self._recent_tag is None
            ):
                return False
            buffer = self._source_buffer
            start_iter = buffer.get_iter_at_offset(max(0, start))
            end_iter = buffer.get_iter_at_offset(max(0, end))
            buffer.apply_tag(self._recent_tag, start_iter, end_iter)
            pair = (
                buffer.create_mark(None, start_iter, True),
                buffer.create_mark(None, end_iter, False),
            )
            self._recent_marks.append(pair)
            while len(self._recent_marks) > self._recent_count:
                self._remove_recent(self._recent_marks[0])
            if not self._recent_persistent:
                GLib.timeout_add(1200, self._expire_recent, pair[0], pair[1])
            return False

        GLib.idle_add(apply)

    def _remove_recent(self, pair: tuple[Gtk.TextMark, Gtk.TextMark]) -> None:
        if pair not in self._recent_marks:
            return
        self._recent_marks.remove(pair)
        buffer = self._source_buffer
        if buffer is None or self._recent_tag is None:
            return
        start, end = pair
        if start.get_buffer() is not buffer or end.get_buffer() is not buffer:
            return
        buffer.remove_tag(
            self._recent_tag,
            buffer.get_iter_at_mark(start),
            buffer.get_iter_at_mark(end),
        )
        buffer.delete_mark(start)
        buffer.delete_mark(end)

    def _expire_recent(self, start: Gtk.TextMark, end: Gtk.TextMark) -> bool:
        for pair in tuple(self._recent_marks):
            if pair[0] is start and pair[1] is end:
                self._remove_recent(pair)
                break
        return False

    def _reset_recent(self) -> None:
        for pair in tuple(self._recent_marks):
            self._remove_recent(pair)
        self._recent_marks.clear()
        self._recent_generation += 1

    def apply_recent_settings(self) -> None:
        """Pick up count/mode changes from the settings page immediately."""
        try:
            recent = self.app.config.data.get("multae", {})
            self._recent_count = max(
                0, min(50, int(recent.get("recent_highlight_count", 5)))
            )
            self._recent_persistent = recent.get("recent_highlight_mode") == "persistent"
        except Exception:
            return
        while len(self._recent_marks) > self._recent_count:
            self._remove_recent(self._recent_marks[0])

    def _on_key(self, _controller, keyval, _keycode, state) -> bool:
        if self._busy:
            return True
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        alt = bool(state & Gdk.ModifierType.ALT_MASK)
        name = Gdk.keyval_name(keyval) or ""
        if ctrl and name.lower() == "s":
            self._save_text()
            return True
        if ctrl and name.lower() == "v" and not alt:
            self._paste_clipboard()
            return True
        if self._vim is None:
            return False
        if name in ("Escape", "Return", "BackSpace", "Delete", "Tab"):
            key = name
        else:
            code = Gdk.keyval_to_unicode(keyval)
            key = chr(code) if code else name
        handled = self._vim.handle_key(key, ctrl=ctrl, alt=alt)
        if handled:
            self._update_vim_status()
        return handled

    def _update_vim_status(self) -> None:
        if self._vim_status is not None and self._vim is not None:
            self._vim_status.set_text(self._vim.status_text())

    def _paste_clipboard(self) -> None:
        if self._busy:
            return
        clipboard = self._text_view.get_clipboard() if self._text_view else None
        if clipboard is None:
            return
        formats = clipboard.get_formats()
        if formats.contain_gtype(Gdk.FileList):
            clipboard.read_value_async(
                Gdk.FileList, GLib.PRIORITY_DEFAULT, None, self._on_paste_files
            )
            return
        clipboard.read_texture_async(None, self._on_paste_texture)

    def _on_paste_texture(self, clipboard, result) -> None:
        texture = None
        try:
            texture = clipboard.read_texture_finish(result)
        except Exception:
            texture = None
        if texture is not None:
            if texture.get_width() * texture.get_height() >= _BUSY_TEXTURE_PIXELS:
                self._begin_busy("正在处理粘贴的图片…")
                GLib.idle_add(self._store_pasted_texture, texture, True)
            else:
                self._store_pasted_texture(texture, False)
            return
        clipboard.read_text_async(None, self._on_paste_text)

    def _store_pasted_texture(self, texture, finish_busy: bool = False) -> bool:
        if self._destroyed:
            return False
        target = self._tmpdir / f"paste-{self._next_media_id}.png"
        try:
            texture.save_to_png(str(target))
            self._add_media_from_bytes(
                target.read_bytes(), "image/png", "粘贴的图片"
            )
        except Exception as exc:
            self._set_status(f"粘贴图片失败：{exc}")
        finally:
            if finish_busy:
                self._end_busy()
        return False

    def _on_paste_text(self, clipboard, result) -> None:
        try:
            text = clipboard.read_text_finish(result)
        except Exception:
            text = None
        if text and self._source_buffer is not None:
            self._source_buffer.insert_at_cursor(text)
            self._text_view.grab_focus() if self._text_view else None

    def _on_paste_files(self, clipboard, result) -> None:
        try:
            values = clipboard.read_value_finish(result)
            files = values.get_files()
        except Exception:
            return
        for file in files:
            self._append_gio_file(file)

    def _on_drop_files(self, _target, value, _x: float, _y: float) -> bool:
        try:
            files = value.get_files()
        except Exception:
            return False
        for file in files:
            self._append_gio_file(file)
        return bool(files)

    def _append_gio_file(self, file: Gio.File) -> int | None:
        path = file.get_path()
        if not path:
            return None
        target = Path(path)
        try:
            size = target.stat().st_size
        except OSError as exc:
            self._set_status(f"读取文件失败：{exc}")
            return None
        mime = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if (
            self._busy
            or size >= _BUSY_MEDIA_BYTES
            or mime.startswith(("video/", "audio/"))
        ):
            self._queue_media_file(target)
            return None
        try:
            data = target.read_bytes()
        except Exception as exc:
            self._set_status(f"读取文件失败：{exc}")
            return None
        return self._add_media_from_bytes(data, mime, target.name)

    def _queue_media_file(self, path: Path) -> None:
        self._file_queue.append(path)
        if not self._busy:
            self._begin_busy(f"正在读取 {path.name}…")
        if not self._file_worker_active:
            self._start_next_file_job()

    def _start_next_file_job(self) -> None:
        if self._destroyed:
            return
        if not self._file_queue:
            self._file_worker_active = False
            self._end_busy()
            return
        path = self._file_queue.pop(0)
        self._file_worker_active = True
        if self._busy_label is not None:
            self._busy_label.set_text(f"正在读取 {path.name}…")
        if self._busy_detail is not None:
            self._busy_detail.set_text("大体积媒体读取中，标签页已暂时锁定")
        threading.Thread(
            target=self._read_file_job, args=(path,), daemon=True
        ).start()

    def _read_file_job(self, path: Path) -> None:
        try:
            data = path.read_bytes()
            mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
            error = ""
        except Exception as exc:
            data = None
            mime = ""
            error = str(exc)
        GLib.idle_add(self._finish_file_job, path, data, mime, error)

    def _finish_file_job(
        self, path: Path, data: bytes | None, mime: str, error: str
    ) -> bool:
        if self._destroyed:
            return False
        try:
            if error:
                self._set_status(f"读取文件失败：{error}")
            elif data is not None:
                self._add_media_from_bytes(data, mime, path.name)
        except Exception as exc:
            self._set_status(f"读取文件失败：{exc}")
        finally:
            self._file_worker_active = False
            self._start_next_file_job()
            if not self._busy and self._text_view is not None:
                self._text_view.grab_focus()
        return False

    def _append_media(self, data: bytes, mime: str, title: str = "") -> int | None:
        return self._add_media_from_bytes(data, mime, title)

    def _add_media_from_bytes(self, data: bytes, mime: str, title: str = "") -> int | None:
        if self._source_buffer is None:
            return None
        if not data:
            self._set_status("媒体为空")
            return None
        media_id = self._next_media_id
        self._next_media_id += 1
        self._pool[media_id] = _PoolItem(
            media_id, data, mime, title or _kind_label(mime), "cover"
        )
        self._rebuild_pool()
        self._insert_media_token(media_id)
        self._update_dirty()
        self._schedule_proxy_jobs()
        self._schedule_preview()
        return media_id

    def _insert_media_token(self, media_id: int) -> None:
        if self._source_buffer is None or media_id not in self._pool:
            return
        item = self._pool[media_id]
        if item.backup:
            item.backup = False
            self._rebuild_pool()
        if not self._editor_expanded:
            self._toggle_editor_expanded()
        self._source_buffer.insert_at_cursor("{{multae:" + str(media_id) + "}}")
        if self._text_view is not None:
            self._text_view.grab_focus()
        self._set_status(f"已插入资源 #{media_id}")

    def _fork_media_from_pool(self, media_id: int) -> None:
        """Create an independent copy of a pool item (same bytes, own layout)."""
        item = self._pool.get(media_id)
        if item is None:
            return
        new_id = self._next_media_id
        self._next_media_id += 1
        source = None
        if item.source is not None:
            source = _MediaSource(
                os.dup(item.source.fd), item.source.offset, item.source.length
            )
        self._pool[new_id] = _PoolItem(
            new_id,
            item.data,
            item.mime,
            item.title,
            item.role,
            item.meta,
            source,
            item.proxy_path,
            item.proxy_key,
        )
        self._rebuild_pool()
        self._insert_media_token(new_id)
        self._update_dirty()
        self._schedule_preview()
        self._set_status(f"已创建独立副本 #{new_id}；可分别调整尺寸")

    def _has_media_token(self, media_id: int) -> bool:
        if self._source_buffer is None:
            return False
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        return any(found == media_id for _match, found, _suffix in self._tokens(text))

    def _move_media_to_backup(self, media_id: int) -> None:
        item = self._pool.get(media_id)
        if item is None or item.backup:
            return
        if self._has_media_token(media_id):
            self._set_status(f"资源 #{media_id} 仍在正文中引用；先删除引用再移入备用池")
            return
        item.backup = True
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"资源 #{media_id} 已移入备用资源池")

    def _restore_media_from_backup(self, media_id: int) -> None:
        item = self._pool.get(media_id)
        if item is None or not item.backup:
            return
        item.backup = False
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"资源 #{media_id} 已移回资源池")

    def _remove_media_from_pool(self, media_id: int) -> None:
        if media_id not in self._pool:
            return
        item = self._pool.pop(media_id, None)
        if item is not None:
            item.close()
        self._rebuild_pool()
        self._refresh_highlights()
        self._update_dirty()
        self._schedule_preview()
        self._set_status(f"已从资源池移除 #{media_id}；正文 token 现在为非法")

    def _category_token_present(self, file_id: int) -> bool:
        if self._source_buffer is None:
            return False
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        return file_id in self._referenced_category_ids(text)

    def _insert_category_token(self, file_id: int) -> None:
        if self._source_buffer is None or file_id not in self._category_pool:
            return
        if self._file_id is not None and file_id == self._file_id:
            self._set_status("不能引用当前 .multae 自身")
            return
        item = self._category_pool[file_id]
        if item.backup:
            item.backup = False
            self._rebuild_pool()
        if not self._editor_expanded:
            self._toggle_editor_expanded()
        self._source_buffer.insert_at_cursor("{{category:" + str(file_id) + "}}")
        if self._text_view is not None:
            self._text_view.grab_focus()
        self._set_status(f"已插入文件引用 #{file_id}")

    def _move_category_to_backup(self, file_id: int) -> None:
        item = self._category_pool.get(file_id)
        if item is None or item.backup:
            return
        if self._category_token_present(file_id):
            self._set_status(f"文件引用 #{file_id} 仍在正文中；先删除引用再移入备用池")
            return
        item.backup = True
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"文件引用 #{file_id} 已移入备用资源池")

    def _restore_category_from_backup(self, file_id: int) -> None:
        item = self._category_pool.get(file_id)
        if item is None or not item.backup:
            return
        item.backup = False
        self._rebuild_pool()
        self._update_dirty()
        self._set_status(f"文件引用 #{file_id} 已移回资源池")

    def _remove_category_from_pool(self, file_id: int) -> None:
        if file_id not in self._category_pool:
            return
        del self._category_pool[file_id]
        self._rebuild_pool()
        self._refresh_highlights()
        self._update_dirty()
        self._schedule_preview()
        self._set_status(
            f"已从资源池移除文件引用 #{file_id}；正文 token 现在缺少文件"
        )

    # -- resource pool ------------------------------------------------
    def _rebuild_pool(self) -> None:
        if self._pool_box is None:
            return
        for box in (self._pool_box, self._backup_box):
            if box is None:
                continue
            while (child := box.get_first_child()) is not None:
                box.remove(child)
        referenced = self._referenced_ids()
        self._pool_refs = tuple(referenced)
        # Typing a token by hand is also an explicit request to use the media;
        # promote it out of the backup pool so save and preview agree.
        for media_id in referenced:
            item = self._pool.get(media_id)
            if item is not None and item.backup:
                item.backup = False
        main_ids = [
            media_id
            for media_id in sorted(self._pool)
            if not self._pool[media_id].backup
        ]
        backup_ids = [
            media_id
            for media_id in sorted(self._pool)
            if self._pool[media_id].backup
        ]
        main_categories = [
            file_id
            for file_id in sorted(self._category_pool)
            if not self._category_pool[file_id].backup
        ]
        backup_categories = [
            file_id
            for file_id in sorted(self._category_pool)
            if self._category_pool[file_id].backup
        ]
        if main_ids or main_categories:
            for media_id in main_ids:
                self._pool_box.append(self._build_pool_card(self._pool[media_id]))
            for file_id in main_categories:
                self._pool_box.append(
                    self._build_category_card(self._category_pool[file_id])
                )
        else:
            self._pool_box.append(self._dim("资源池为空"))
        if self._backup_box is not None:
            if backup_ids or backup_categories:
                for media_id in backup_ids:
                    self._backup_box.append(self._build_pool_card(self._pool[media_id]))
                for file_id in backup_categories:
                    self._backup_box.append(
                        self._build_category_card(self._category_pool[file_id])
                    )
            else:
                self._backup_box.append(self._dim("没有备用资源"))

    def _build_pool_card(self, item: _PoolItem) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        card.add_css_class("multae-pool-card")
        insert = Gtk.Button()
        insert.add_css_class("multae-pool-insert")
        insert.set_tooltip_text(f"在光标处插入 {{{{multae:{item.media_id}}}}}")
        insert.connect("clicked", lambda _b, mid=item.media_id: self._insert_media_token(mid))
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.append(self._pool_preview(item))
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label=item.display_title, xalign=0)
        title.add_css_class("multae-pool-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(18)
        labels.append(title)
        meta = Gtk.Label(
            label=f"{_kind_label(item.mime)} · {_human_size(item.size)}", xalign=0
        )
        meta.add_css_class("multae-pool-meta")
        labels.append(meta)
        ident = Gtk.Label(label=f"{{{{multae:{item.media_id}}}}}", xalign=0)
        ident.add_css_class("multae-pool-id")
        labels.append(ident)
        box.append(labels)
        insert.set_child(box)
        card.append(insert)
        fork = Gtk.Button(icon_name="edit-copy-symbolic")
        fork.add_css_class("flat")
        fork.set_tooltip_text("创建独立副本（可单独调整尺寸）")
        fork.connect("clicked", lambda _b, mid=item.media_id: self._fork_media_from_pool(mid))
        card.append(fork)
        if item.backup:
            restore = Gtk.Button(label="移回")
            restore.add_css_class("multae-pool-backup")
            restore.set_tooltip_text("移回资源池")
            restore.connect(
                "clicked", lambda _b, mid=item.media_id: self._restore_media_from_backup(mid)
            )
            card.append(restore)
        else:
            referenced = self._has_media_token(item.media_id)
            backup = Gtk.Button(label="备用")
            backup.add_css_class("multae-pool-backup")
            backup.set_sensitive(not referenced)
            backup.set_tooltip_text(
                "正文仍在引用；先删除引用，再移入备用资源池（仅本次会话，不写入 .multae）"
                if referenced
                else "移入备用资源池（仅本次会话，不写入 .multae）"
            )
            backup.connect(
                "clicked", lambda _b, mid=item.media_id: self._move_media_to_backup(mid)
            )
            card.append(backup)
        remove = Gtk.Button(label="×")
        remove.add_css_class("multae-pool-remove")
        remove.set_tooltip_text("从资源池移除")
        remove.connect(
            "clicked", lambda _b, mid=item.media_id: self._remove_media_from_pool(mid)
        )
        card.append(remove)
        return card

    def _build_category_card(self, item: _CategoryItem) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        card.add_css_class("multae-pool-card")
        insert = Gtk.Button()
        insert.add_css_class("multae-pool-insert")
        insert.set_tooltip_text(f"在光标处插入 {{{{category:{item.file_id}}}}}")
        insert.connect(
            "clicked",
            lambda _b, fid=item.file_id: self._insert_category_token(fid),
        )
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        image = Gtk.Image.new_from_icon_name("text-x-generic-symbolic")
        image.set_pixel_size(32)
        image.set_size_request(40, 58)
        box.append(image)
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(label=item.display_title, xalign=0)
        title.add_css_class("multae-pool-title")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(18)
        labels.append(title)
        meta = Gtk.Label(label=item.meta_text, xalign=0)
        meta.add_css_class("multae-pool-meta")
        labels.append(meta)
        ident = Gtk.Label(label=f"{{{{category:{item.file_id}}}}}", xalign=0)
        ident.add_css_class("multae-pool-id")
        labels.append(ident)
        box.append(labels)
        insert.set_child(box)
        card.append(insert)
        if item.backup:
            restore = Gtk.Button(label="移回")
            restore.add_css_class("multae-pool-backup")
            restore.set_tooltip_text("移回资源池")
            restore.connect(
                "clicked",
                lambda _b, fid=item.file_id: self._restore_category_from_backup(fid),
            )
            card.append(restore)
        else:
            referenced = self._category_token_present(item.file_id)
            backup = Gtk.Button(label="备用")
            backup.add_css_class("multae-pool-backup")
            backup.set_sensitive(not referenced)
            backup.set_tooltip_text(
                "正文仍在引用；先删除引用，再移入备用资源池（仅本次会话，不写入 .multae）"
                if referenced
                else "移入备用资源池（仅本次会话，不写入 .multae）"
            )
            backup.connect(
                "clicked",
                lambda _b, fid=item.file_id: self._move_category_to_backup(fid),
            )
            card.append(backup)
        remove = Gtk.Button(label="×")
        remove.add_css_class("multae-pool-remove")
        remove.set_tooltip_text("从资源池移除")
        remove.connect(
            "clicked",
            lambda _b, fid=item.file_id: self._remove_category_from_pool(fid),
        )
        card.append(remove)
        return card

    def _pool_preview(self, item: _PoolItem) -> Gtk.Widget:
        if item.kind == "image":
            try:
                picture = Gtk.Picture.new_for_paintable(
                    Gdk.Texture.new_from_bytes(GLib.Bytes.new(item.data))
                )
                picture.add_css_class("multae-pool-thumb")
                picture.set_size_request(86, 58)
                picture.set_can_shrink(True)
                return picture
            except Exception:
                pass
        icon = {"video": "video-x-generic-symbolic", "audio": "audio-x-generic-symbolic"}.get(
            item.kind, "text-x-generic-symbolic"
        )
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(36)
        image.set_size_request(86, 58)
        return image

    def _choose_media(self, kind: str) -> None:
        if self._busy:
            return
        kind_label = {"image": "图片", "video": "视频", "file": "文件"}.get(kind, "文件")
        dialog = Gtk.FileDialog(title=f"选择{kind_label}")
        filt = Gtk.FileFilter()
        filt.set_name("媒体文件")
        if kind == "image":
            filt.add_mime_type("image/*")
        elif kind == "video":
            filt.add_mime_type("video/*")
        else:
            filt.add_pattern("*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filt)
        dialog.set_filters(filters)
        dialog.open(self.get_root(), None, self._on_media_chosen, kind)

    def _on_media_chosen(self, dialog, result, kind: str) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file is not None:
            self._append_gio_file(file)

    # -- preview ------------------------------------------------------
    def _on_media_uri(self, request) -> None:
        match = re.search(r"/(\d+)$", request.get_uri() or "")
        item = self._pool.get(int(match.group(1))) if match else None
        if item is None:
            request.finish_error(
                GLib.Error.new_literal(
                    Gio.io_error_quark(), "media not found", Gio.IOErrorEnum.NOT_FOUND
                )
            )
            return
        if item.data is None:
            request.finish_error(
                GLib.Error.new_literal(
                    Gio.io_error_quark(), "media is streamed over HTTP", Gio.IOErrorEnum.NOT_SUPPORTED
                )
            )
            return
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(item.data))
        request.finish(stream, len(item.data), item.mime)

    def _preview_media_url(self, media_id: int, mime: str) -> str:
        if (
            self._httpd is not None
            and mime.startswith(("video/", "audio/"))
            and media_id in self._pool
        ):
            item = self._pool[media_id]
            route = "proxy" if item.proxy_path is not None else "media"
            port = self._httpd.server_address[1]
            return (
                f"http://127.0.0.1:{port}/{route}/{self._media_token}/{media_id}"
            )
        return f"multae-media://media/{media_id}"

    def _make_preview(self) -> WebKit.WebView:
        preview = WebKit.WebView(web_context=self._web_context)
        preview.set_hexpand(True)
        preview.set_vexpand(True)
        manager = preview.get_user_content_manager()
        for name in ("copyCode", "openLink", "openFile", "multae"):
            manager.register_script_message_handler(name)
        manager.connect("script-message-received::copyCode", self._on_copy_code)
        manager.connect("script-message-received::openLink", self._on_open_link)
        manager.connect("script-message-received::openFile", self._on_open_file)
        manager.connect("script-message-received::multae", self._on_multae_message)
        preview.connect("decide-policy", self._on_decide_policy)
        return preview

    def _pending_proxy_ids(self) -> set[int]:
        pending: set[int] = set()
        for media_id in self._proxy_jobs:
            item = self._pool.get(media_id)
            if (
                item is not None
                and item.kind == "video"
                and item.proxy_path is None
            ):
                pending.add(media_id)
        return pending

    def _embeds(self, text: str | None = None) -> tuple[dict[int, tuple[str, bytes | None]], dict[int, dict[str, str]]]:
        embeds: dict[int, tuple[str, bytes | None]] = {}
        options: dict[int, dict[str, str]] = {}
        for media_id, item in self._pool.items():
            if text is not None and not re.search(
                r"\{\{multae:" + str(media_id) + r"\}\}", text
            ):
                continue
            embeds[media_id] = (item.mime, item.data)
            options[media_id] = _meta_options(item.meta)
        return embeds, options

    def _render_text(self, text: str | None = None) -> str:
        if text is None:
            if self._source_buffer is None:
                return render_document("")
            text = self._source_buffer.get_text(
                self._source_buffer.get_start_iter(),
                self._source_buffer.get_end_iter(),
                True,
            )
        embeds, options = self._embeds(text)
        refs = self.app.file_refs_for_text(text, exclude_file_id=self._file_id)
        return render_document(
            text,
            embeds,
            options,
            refs,
            self._preview_media_url,
            body_cache=self._body_cache,
            cache_context=self._pool_signature(),
            pending_media=self._pending_proxy_ids(),
        )

    def _render_body_text(self, text: str) -> str:
        embeds, options = self._embeds(text)
        refs = self.app.file_refs_for_text(text, exclude_file_id=self._file_id)
        return self._body_cache.render(
            text,
            embeds,
            options,
            refs,
            self._preview_media_url,
            context=self._pool_signature(),
            pending_media=self._pending_proxy_ids(),
        )

    def _schedule_preview(self) -> None:
        if self._preview is None:
            return
        self._preview_stale = True
        if not self._auto_preview:
            self._update_preview_controls()
            return
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
        self._preview_timer = GLib.timeout_add(120, self._flush_preview)

    def _flush_preview(self) -> bool:
        self._preview_timer = None
        self._preview_stale = False
        self._update_preview_controls()
        if self._preview_container is None or self._source_buffer is None:
            return False
        self._preview_text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        if self._preview is not None and self._preview_ready:
            body = self._render_body_text(self._preview_text)
            if "data-tex=" in body and not self._preview_has_math:
                # The static page was built without KaTeX; a full reload is
                # cheaper and correct when math first appears.
                self._preview_ready = False
            else:
                script = "window.__multaeSetBody(" + json.dumps(body) + ");"
                try:
                    self._preview.evaluate_javascript(
                        script, -1, None, None, None, None, None
                    )
                except Exception:
                    self._preview_ready = False
                return False
        if self._preview_pending is not None:
            self._preview_container.remove_overlay(self._preview_pending)
            self._preview_pending = None
        replacement = self._make_preview()
        replacement.set_opacity(0.0)
        replacement.set_can_target(False)
        self._preview_generation += 1
        generation = self._preview_generation
        self._preview_pending = replacement
        self._preview_container.add_overlay(replacement)
        replacement.connect(
            "load-changed", self._on_preview_load_changed, generation
        )
        GLib.idle_add(self._load_preview_html)
        return False

    def _on_preview_load_changed(self, webview, event, generation: int) -> None:
        if generation != self._preview_generation or webview is not self._preview_pending:
            return
        if event == WebKit.LoadEvent.FINISHED:
            old = self._preview
            self._preview = webview
            self._preview_pending = None
            webview.set_opacity(1.0)
            webview.set_can_target(True)
            self._preview_ready = True
            if old is not None and old is not webview:
                self._preview_container.remove_overlay(old)

    def _on_initial_preview_loaded(self, _webview, event) -> None:
        if event == WebKit.LoadEvent.FINISHED:
            self._preview_ready = True

    def _load_preview_html(self) -> bool:
        target = self._preview_pending or self._preview
        if target is None:
            return False
        self._preview_has_math = has_math(self._preview_text)
        target.load_html(self._render_text(self._preview_text), None)
        return False

    def _refresh_all_previews(self) -> None:
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
            self._preview_timer = None
        self._preview_stale = False
        self._flush_preview()

    def _on_auto_preview_toggled(self, button) -> None:
        self._auto_preview = bool(button.get_active())
        try:
            config = self.app.config.data.setdefault("multae", {})
            config["auto_preview"] = self._auto_preview
            self.app.config.save()
        except Exception:
            pass
        if self._auto_preview:
            self._refresh_all_previews()
        else:
            if self._preview_timer is not None:
                GLib.source_remove(self._preview_timer)
                self._preview_timer = None
            if self._source_buffer is not None:
                text = self._source_buffer.get_text(
                    self._source_buffer.get_start_iter(),
                    self._source_buffer.get_end_iter(),
                    True,
                )
                self._preview_stale = text != self._preview_text
            else:
                self._preview_stale = False
        self._update_preview_controls()

    def _update_preview_controls(self) -> None:
        if self._refresh_button is not None:
            self._refresh_button.set_sensitive(self._preview_stale)
            if self._preview_stale:
                self._refresh_button.add_css_class("suggested-action")
            else:
                self._refresh_button.remove_css_class("suggested-action")
        if self._preview_hint is not None:
            self._preview_hint.set_text(
                "内容已变更，点击刷新" if self._preview_stale else "已同步"
            )

    # -- save ---------------------------------------------------------
    def _canonicalize(self, text: str) -> tuple[str, dict[int, _PoolItem], list[int]]:
        order = self._referenced_ids(text)
        remap = {old: new for new, old in enumerate(order, 1)}
        out: list[str] = []
        last = 0
        for match, media_id, suffix in self._tokens(text):
            if suffix is None and media_id in remap:
                out.append(text[last:match.start()])
                out.append("{{multae:" + str(remap[media_id]) + "}}")
                last = match.end()
        out.append(text[last:])
        pool: dict[int, _PoolItem] = {}
        for old, new in remap.items():
            item = self._pool[old]
            item.media_id = new
            pool[new] = item
        next_id = len(order) + 1
        referenced = set(order)
        for old, item in sorted(self._pool.items()):
            if old in referenced:
                continue
            item.media_id = next_id
            pool[next_id] = item
            next_id += 1
        return "".join(out), pool, list(range(1, len(order) + 1))

    def _body_to_pua(
        self, text: str, main_ids: list[int] | None = None
    ) -> tuple[str, dict[int, int]]:
        if main_ids is None:
            main_ids = list(range(1, len(self._referenced_ids(text)) + 1))
        mapping = {media_id: index for index, media_id in enumerate(main_ids)}
        out: list[str] = []
        cursor = 0
        for match, media_id, suffix in self._tokens(text):
            if suffix is not None or media_id not in mapping:
                continue
            out.append(text[cursor:match.start()])
            out.append(multae.token_for_index(mapping[media_id]))
            cursor = match.end()
        out.append(text[cursor:])
        return "".join(out), mapping

    def _prepare_save(self) -> tuple[str, str, list[multae.MediaItem], int] | None:
        """Prepare a save on the UI thread and return a stable write plan.

        The actual byte copy may run in a worker thread.  Media slices are
        described by file descriptors so no large payload is materialised.
        """
        if self._source_buffer is None:
            return None
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        canonical, pool, main_ids = self._canonicalize(text)
        if canonical != text:
            cursor = self._source_buffer.get_iter_at_mark(
                self._source_buffer.get_insert()
            ).get_offset()
            self._loading = True
            try:
                self._source_buffer.set_text(canonical)
                self._source_buffer.place_cursor(
                    self._source_buffer.get_iter_at_offset(min(cursor, len(canonical)))
                )
            finally:
                self._loading = False
        self._pool = pool
        self._next_media_id = (max(pool) + 1) if pool else 1
        pua_body, _mapping = self._body_to_pua(canonical, main_ids)
        items: list[multae.MediaItem] = []
        total = len(pua_body.encode("utf-8"))
        for media_id in main_ids:
            item = pool.get(media_id)
            if item is None:
                continue
            kwargs = {
                "mime": item.mime,
                "title": item.title,
                "role": item.role,
                "meta": item.meta,
            }
            if item.data is not None:
                items.append(multae.MediaItem(data=item.data, **kwargs))
                total += len(item.data)
            elif item.source is not None:
                items.append(
                    multae.MediaItem(
                        source_fd=item.source.fd,
                        source_offset=item.source.offset,
                        source_length=item.source.length,
                        **kwargs,
                    )
                )
                total += item.source.length
        return canonical, pua_body, items, total

    def _write_document(self, pua_body: str, items: list[multae.MediaItem]) -> None:
        multae.write_v1_document(
            self.path,
            pua_body,
            items,
            text_format=self._body_format or "text/markdown",
            allow_empty=not pua_body and not items,
        )

    def _after_save(self, canonical: str) -> None:
        if self._destroyed:
            return
        if self.reader is not None:
            self.reader.close()
        self.reader = multae.MultaeReader(self.path)
        main_ids = set(self._referenced_ids(canonical))
        for media_id, item in list(self._pool.items()):
            if media_id not in main_ids and not item.backup:
                item.close()
                del self._pool[media_id]
        self._next_media_id = (max(self._pool) + 1) if self._pool else 1
        category_ids = set(self._referenced_category_ids(canonical))
        for file_id, item in list(self._category_pool.items()):
            if file_id not in category_ids and not item.backup:
                del self._category_pool[file_id]
        self._category_refs = tuple(
            file_id
            for file_id in self._referenced_category_ids(canonical)
            if file_id in self._category_pool
        )
        self._saved_text = canonical
        self._saved_pool_sig = self._pool_signature(main_only=True)
        self._loaded_mtime_ns = self._mtime()
        self.dirty = False
        self._rebuild_pool()
        self._refresh_highlights()
        self._preview_text = canonical
        self._refresh_all_previews()
        self._update_dirty()
        self._set_status("已保存")

    def _start_save_job(
        self, canonical: str, pua_body: str, items: list[multae.MediaItem]
    ) -> None:
        worker_items: list[multae.MediaItem] = []
        try:
            for item in items:
                if item.source_fd is not None:
                    worker_items.append(
                        replace(item, source_fd=os.dup(item.source_fd))
                    )
                else:
                    worker_items.append(item)
        except OSError:
            for item in worker_items:
                if item.source_fd is not None:
                    try:
                        os.close(item.source_fd)
                    except OSError:
                        pass
            raise
        self._save_worker_active = True
        self._begin_busy("正在保存…")
        if self._busy_detail is not None:
            self._busy_detail.set_text("大体积数据回写中，其他标签页仍可正常使用")
        threading.Thread(
            target=self._save_worker,
            args=(pua_body, worker_items, canonical),
            daemon=True,
        ).start()

    def _save_worker(
        self, pua_body: str, items: list[multae.MediaItem], canonical: str
    ) -> None:
        error = ""
        try:
            self._write_document(pua_body, items)
        except Exception as exc:  # pragma: no cover - defensive UI path
            error = str(exc)
        finally:
            for item in items:
                if item.source_fd is not None:
                    try:
                        os.close(item.source_fd)
                    except OSError:
                        pass
        GLib.idle_add(self._finish_save_job, canonical, error)

    def _finish_save_job(self, canonical: str, error: str) -> bool:
        self._save_worker_active = False
        if self._destroyed:
            self._saving = False
            return False
        if error:
            self.app._error(f"保存 .multae 失败：{error}")
            self._set_status(f"保存失败：{error}")
        else:
            try:
                self._after_save(canonical)
            except Exception as exc:
                self.app._error(f"保存 .multae 失败：{exc}")
                self._set_status(f"保存失败：{exc}")
        self._saving = False
        self._end_busy()
        return False

    def _snapshot_before_save(self) -> bool:
        """Keep the previous on-disk version before an atomic rewrite.

        A hardlink is cheap even for a multi-gigabyte document; the save
        itself replaces the inode, so the link becomes an immutable copy.
        Failure is reported so the caller can ask before saving without it.
        """
        if self.reader is None or not self.path.is_file():
            return True
        try:
            if self.path.stat().st_size <= 0:
                return True
            versions = max(
                1, int(getattr(self.app.config, "multae_history_versions", 3))
            )
            days = max(1, int(getattr(self.app.config, "multae_history_days", 7)))
            created = self.app.history.snapshot_file(
                self.path,
                max_versions=versions,
                max_days=days,
            )
        except Exception as exc:
            self._set_status(f"保存前历史快照失败：{exc}")
            return False
        if created:
            self._set_status("已保留上一版快照")
        return True

    def _show_history(self) -> None:
        if self._history_popover is not None:
            self._history_popover.popdown()
            self._history_popover = None
        if self._history_button is None:
            return
        try:
            versions = self.app.history.file_versions(self.path)
        except Exception as exc:
            self.app._error(f"读取历史快照失败：{exc}")
            return
        popover = Gtk.Popover()
        popover.set_parent(self._history_button)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(8)
        box.set_margin_end(8)
        title = Gtk.Label(label="历史快照", xalign=0)
        title.add_css_class("heading")
        box.append(title)
        if not versions:
            empty = Gtk.Label(
                label="还没有快照。每次保存前会自动保留旧版本。",
                xalign=0,
                wrap=True,
            )
            empty.add_css_class("dim-label")
            box.append(empty)
        else:
            listing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            for entry in versions:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                stamp = time.strftime(
                    "%Y-%m-%d %H:%M:%S",
                    time.localtime(float(entry.get("saved_at", 0))),
                )
                size = float(entry.get("size", 0)) / (1024 * 1024)
                label = Gtk.Label(
                    label=f"{stamp} · {size:.1f} MB",
                    xalign=0,
                )
                label.set_hexpand(True)
                row.append(label)
                restore = Gtk.Button(label="恢复")
                restore.connect(
                    "clicked",
                    lambda _b, item=entry: self._confirm_restore_history(item),
                )
                row.append(restore)
                listing.append(row)
            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroller.set_min_content_width(320)
            scroller.set_max_content_height(300)
            scroller.set_child(listing)
            box.append(scroller)
        close = Gtk.Button(label="关闭")
        close.set_halign(Gtk.Align.END)
        close.connect("clicked", lambda _b: popover.popdown())
        box.append(close)
        popover.set_child(box)
        self._history_popover = popover
        popover.connect(
            "closed",
            lambda p: setattr(self, "_history_popover", None)
            if self._history_popover is p
            else None,
        )
        popover.popup()

    def _confirm_restore_history(self, entry: dict) -> None:
        if self._history_popover is not None:
            self._history_popover.popdown()
        stamp = time.strftime(
            "%Y-%m-%d %H:%M:%S",
            time.localtime(float(entry.get("saved_at", 0))),
        )
        message = (
            f"用 {stamp} 的快照替换当前文件？\n\n"
            "恢复前会先为当前磁盘版本再保存一份快照。"
        )
        if self.dirty:
            message += "\n\n当前有未保存修改，恢复会丢弃它们。"
        self.app._confirm(
            "恢复历史版本",
            message,
            lambda: self._restore_history_version(entry),
            yes="恢复",
        )

    def _restore_history_version(self, entry: dict) -> None:
        if self._busy or self._saving:
            self._set_status("当前忙碌，暂时不能恢复历史版本")
            return
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            self.app._error("历史快照名称无效")
            return
        try:
            source = self.app.history.file_snapshot_path(self.path, name)
        except Exception as exc:
            self.app._error(f"无法读取历史快照：{exc}")
            return
        # Preserve the version that is about to be replaced as well.
        self._snapshot_before_save()
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        self._dispose_pool()
        temporary: Path | None = None
        try:
            fd, temporary_name = tempfile.mkstemp(
                dir=str(self.path.parent), prefix=".restore-", suffix=".multae"
            )
            temporary = Path(temporary_name)
            with source.open("rb") as src, os.fdopen(fd, "wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
                dst.flush()
                os.fsync(dst.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
            temporary = None
        except Exception as exc:
            self.app._error(f"恢复历史版本失败：{exc}")
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            self._load_reader()
            return
        self._body_cache.reset()
        self._load_reader()
        self._set_status(f"已恢复历史版本：{name}")

    def _save_text(self, *, confirmed: bool = False) -> None:
        if (
            self.reader is None
            or self._source_buffer is None
            or self._saving
            or self._busy
        ):
            return
        # A large file can legitimately shrink, but an empty or near-empty
        # rewrite is much more often an accidental Ctrl+S on a blank buffer.
        # Ask before replacing a substantial file with <10% of its bytes.
        try:
            old_size = self.path.stat().st_size
        except OSError:
            old_size = 0
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        self_refs = self._self_category_refs(text)
        if self_refs:
            self.app._error(
                "不能引用当前 .multae 自身："
                + "、".join(f"{{{{category:{file_id}}}}}" for file_id in self_refs)
            )
            self._set_status("保存已取消：不能引用自身")
            return
        main_ids = self._referenced_ids(text)
        new_total = len(text.encode("utf-8"))
        for media_id in main_ids:
            item = self._pool.get(media_id)
            if item is not None:
                new_total += item.size
        if (
            not confirmed
            and old_size > 0
            and (new_total == 0 or (old_size >= 1_000_000 and new_total * 10 < old_size))
        ):
            self.app._confirm(
                "确认保存？",
                f"当前文件约 {old_size / (1024 * 1024):.1f} MB，"
                f"这次只会写入约 {new_total / (1024 * 1024):.2f} MB。"
                "如果这是误操作，请取消；确认后原内容会被替换。",
                lambda: self._save_text(confirmed=True),
                yes="仍然保存",
            )
            return
        if not self._snapshot_before_save() and not confirmed:
            self.app._confirm(
                "无法创建历史快照",
                "保存前无法保留旧版本。仍要保存吗？",
                lambda: self._save_text(confirmed=True),
                yes="仍然保存",
            )
            return
        self._saving = True
        try:
            prepared = self._prepare_save()
            if prepared is None:
                return
            canonical, pua_body, items, total = prepared
            # Small text-only saves stay instantaneous.  Large payloads copy
            # on a worker so the overlay keeps animating and other tabs stay
            # responsive while the atomic rewrite is in flight.
            if total >= _SAVE_BUSY_BYTES or any(
                item.source_fd is not None for item in items
            ):
                self._start_save_job(canonical, pua_body, items)
            else:
                self._write_document(pua_body, items)
                self._after_save(canonical)
        except Exception as exc:
            self.app._error(f"保存 .multae 失败：{exc}")
            self._set_status(f"保存失败：{exc}")
        finally:
            if not self._save_worker_active:
                self._saving = False

    # -- embed interactions -------------------------------------------
    def _update_embed_metadata(
        self, media_id: int, *, width: int | None = None, align: str | None = None
    ) -> None:
        item = self._pool.get(media_id)
        if item is None:
            return
        options = _meta_options(item.meta)
        if width is not None:
            options["w"] = str(max(80, min(1600, width)))
        if align in ("left", "center", "right"):
            options["align"] = align
        item.meta = _options_meta(options)
        self._update_dirty()
        self._schedule_preview()
        self._set_status("已更新媒体布局")

    def _on_open_file(self, _manager, value) -> None:
        try:
            file_id = int(value.to_string().strip())
        except (AttributeError, TypeError, ValueError):
            return
        self.app._open_file(file_id)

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
            self._remove_media_from_pool(int(payload.get("id", 0)))
        elif action == "reorder":
            self._reorder_tokens(
                int(payload.get("from", 0)), int(payload.get("to", 0))
            )

    def _reorder_tokens(self, source_id: int, target_id: int) -> None:
        if self._source_buffer is None or source_id == target_id:
            return
        text = self._source_buffer.get_text(
            self._source_buffer.get_start_iter(),
            self._source_buffer.get_end_iter(),
            True,
        )
        matches = list(_TOKEN_RE.finditer(text))
        tokens = [match.group(0) for match in matches]
        ids = [int(match.group(1)) for match in matches]
        if source_id not in ids or target_id not in ids:
            return
        source_pos = ids.index(source_id)
        target_pos = ids.index(target_id)
        tokens.pop(source_pos)
        if source_pos < target_pos:
            target_pos -= 1
        tokens.insert(target_pos, "{{multae:" + str(source_id) + "}}")
        parts: list[str] = []
        last = 0
        for match, token in zip(matches, tokens):
            parts.append(text[last : match.start()])
            parts.append(token)
            last = match.end()
        parts.append(text[last:])
        self._source_buffer.set_text("".join(parts))
        self._set_status("已调整媒体顺序")

    def _on_copy_code(self, _manager, value) -> None:
        try:
            text = value.to_string()
        except Exception:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set_content(
                Gdk.ContentProvider.new_for_bytes(
                    "text/plain;charset=utf-8", GLib.Bytes.new(text.encode("utf-8"))
                )
            )
        self._set_status("代码已复制")

    def _open_media(self, media_id: int) -> None:
        item = self._pool.get(media_id)
        if item is None:
            return
        target = self._tmpdir / f"media-{media_id}{_suffix_for(item.mime)}"
        try:
            if item.data is not None:
                target.write_bytes(item.data)
            elif item.source is not None:
                with target.open("wb") as handle:
                    position = 0
                    while position < item.source.length:
                        chunk = item.source.read(
                            position, min(_HTTP_CHUNK, item.source.length - position)
                        )
                        if not chunk:
                            break
                        handle.write(chunk)
                        position += len(chunk)
            else:
                raise OSError("media has no data or source")
            Gio.AppInfo.launch_default_for_uri(target.as_uri(), None)
        except Exception as exc:
            self._set_status(f"无法打开媒体：{exc}")

    def _open_embed_uri(self, uri: str) -> bool:
        if not uri.startswith("multae-external:"):
            return False
        try:
            media_id = int(uri.split(":", 1)[1])
        except ValueError:
            return False
        self._open_media(media_id)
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
            self._set_status(f"无法打开链接：{uri}")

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

    # -- misc ---------------------------------------------------------
    def _verify(self) -> None:
        if self.reader is None:
            return
        try:
            count = self.reader.verify()
        except Exception as exc:
            self.app._error(f"校验失败：{exc}")
            return
        self._set_status(f"校验通过：{count} 个 packet")

    def _set_status(self, text: str) -> None:
        if self._status is not None:
            self._status.set_text(text)

    def tab_title(self) -> str:
        return f"{self.path.name} ●" if self.dirty else self.path.name

    def _force_close(self) -> None:
        close = getattr(self.app, "_force_close_multae", None)
        if close is not None:
            close(self.path)

    def _request_close(self) -> None:
        close = getattr(self.app, "_request_close_multae", None)
        if close is not None:
            close(self.path)

    def _on_destroy(self, _widget) -> None:
        self._destroyed = True
        self._file_queue.clear()
        for proc in list(self._proxy_jobs.values()):
            if proc is None:
                continue
            try:
                proc.terminate()
            except OSError:
                pass
        self._proxy_jobs.clear()
        if self._busy_spinner is not None:
            self._busy_spinner.stop()
        if self._monitor_timer is not None:
            GLib.source_remove(self._monitor_timer)
        if self._preview_timer is not None:
            GLib.source_remove(self._preview_timer)
        if self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            def stop_server() -> None:
                try:
                    httpd.shutdown()
                    httpd.server_close()
                except Exception:
                    pass
            threading.Thread(target=stop_server, daemon=True).start()
        self._dispose_pool()
        if self.reader is not None:
            self.reader.close()
            self.reader = None
        try:
            for child in self._tmpdir.iterdir():
                child.unlink(missing_ok=True)
            self._tmpdir.rmdir()
        except Exception:
            pass
