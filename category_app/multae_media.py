"""Media primitives and the loopback range server for ``.multae``.

The editor keeps media either in memory or as a slice of an open packet file.
This module only knows how to read those slices and answer HTTP range requests;
it deliberately has no GTK or editor-window dependency.
"""

from __future__ import annotations

import http.server
import os
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

_HTTP_CHUNK = 256 * 1024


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


def _human_size(value: int) -> str:
    size = float(value)
    for unit in ("B", "K", "M", "G"):
        if size < 1024 or unit == "G":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{value} B"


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


