"""Read-only web/PWA reader: a small HTTP API over the existing library.

This is a deliberately small prototype.  It never writes to PostgreSQL, never
edits files and never exposes the desktop GTK application.  The API is served
from the same process as the static web shell; rendered Markdown keeps the
desktop renderer's local KaTeX support.

Run with::

    python -m category_app.web_reader --port 8765

The server is intended for loopback use or a trusted LAN without authentication.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import shutil
import sys
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, quote, unquote, urlsplit

import multae

from . import db, markdown_render, service
from .special_tokens import FILE_REF_RE

MAX_TEXT_BYTES = 8 * 1024 * 1024
MAX_MEDIA_BYTES = 64 * 1024 * 1024
MAX_INLINE_ATTACHMENT_BYTES = 1024 * 1024

_TEXT_MIMES = {
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-yaml",
}
_TEXT_SUFFIXES = {".md", ".markdown", ".mdown", ".txt", ".text", ".json", ".yaml", ".yml"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif", ".svg"}

_STATIC_FILES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "/service-worker.js": ("service-worker.js", "text/javascript; charset=utf-8"),
    "/favicon.ico": ("icons/icon-192.png", "image/png"),
    "/icons/icon-192.png": ("icons/icon-192.png", "image/png"),
    "/icons/icon-512.png": ("icons/icon-512.png", "image/png"),
}

_READER_HEAD = """\
<script>
(function () {
  function send(message) {
    try {
      window.parent.postMessage(
        Object.assign({source: "category-reader"}, message),
        window.location.origin
      );
    } catch (error) {}
  }
  var handlers = {
    openLink: {
      postMessage: function (href) {
        if (typeof href === "string") send({type: "open-link", href: href});
      }
    },
    openFile: {
      postMessage: function (fileId) {
        var id = Number(fileId);
        if (Number.isFinite(id)) send({type: "open-file", fileId: id});
      }
    }
  };
  window.webkit = window.webkit || {};
  window.webkit.messageHandlers = Object.assign(
    window.webkit.messageHandlers || {},
    handlers
  );
})();
</script>
<style id="reader-content-style">
  :root { color-scheme: light; }
  body {
    margin: 0;
    padding: 26px 34px;
    color: #24322e;
    background: #fffdf8;
    line-height: 1.78;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }
  article { max-width: 900px; }
  article > * { content-visibility: visible; }
  ::selection { background: rgba(35, 94, 87, 0.16); }
  h1, h2, h3, h4 {
    color: #17332f;
    font-family: "Noto Serif CJK SC", "Source Han Serif SC", "Songti SC", Georgia, "Times New Roman", serif;
    letter-spacing: -0.015em;
  }
  h1 { margin-top: 0.1em; font-size: 1.85em; border-bottom-color: #e4dccb; }
  h2 { font-size: 1.45em; border-bottom: 1px solid #eee7d8; padding-bottom: 0.18em; }
  h3 { font-size: 1.2em; }
  a { color: #1f6058; text-decoration-color: rgba(35, 94, 87, 0.35); text-underline-offset: 2px; }
  a:hover { color: #173e39; text-decoration-color: currentColor; }
  blockquote {
    margin: 1.1em 0;
    padding: 0.35em 1.1em;
    color: #4d5b56;
    border-left: 3px solid #b68137;
    border-radius: 0 8px 8px 0;
    background: #faf7ef;
  }
  code { background: #f4f0e5; color: #3f4d48; border-radius: 4px; }
  pre { background: #f8f5ed; }
  .code-block { margin: 1em 0; border-color: #e4dccd; border-radius: 10px; background: #f8f5ed; }
  .code-block pre { background: transparent; }
  .code-lang { color: #8a8375; }
  .copy-code { border-color: #d8d0c0; background: #fffdf8d9; }
  th, td { border-color: #e0d8c8; }
  th { background: #faf7ef; }
  hr { margin: 2em 0; border: 0; border-top: 1px solid #e5dccb; }
  img { content-visibility: visible; border-radius: 8px; }
  .multae-embed-figure { margin: 1.2em 0; user-select: text; }
  .multae-embed-video, .multae-embed-image { border-radius: 10px; }
  .category-file-card {
    margin: 0.35em 0;
    padding: 8px 11px;
    border-color: #e0d8c8;
    border-radius: 9px;
    background: #faf7ef;
  }
  .category-file-card:hover { background: #f2f7f5; border-color: #b6cfc7; }
  .category-file-card:focus { outline: 2px solid #b68137; outline-offset: 2px; }
  .category-file-title { color: #22302c; }
  .category-file-meta { color: #79847f; }
  .math-display { margin: 1em 0; padding: 0.15em 0; }
  .multae-media-tools,
  .multae-resize-handle,
  .multae-drag-handle,
  .category-pos-nav { display: none !important; }
  .category-file-card { cursor: pointer; }
  @media (max-width: 640px) {
    body { padding: 14px 16px; line-height: 1.72; }
    h1 { font-size: 1.65em; }
    h2 { font-size: 1.34em; }
    h3 { font-size: 1.15em; }
    .code-block pre { padding-left: 12px; padding-right: 40px; }
    table { display: block; max-width: 100%; overflow-x: auto; }
  }
</style>
"""


class ReaderError(Exception):
    """An error that can be returned to the HTTP client."""

    status = 500

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class NotFoundError(ReaderError):
    status = 404


class BadRequestError(ReaderError):
    status = 400


class FileTooLargeError(ReaderError):
    status = 413


class UnsupportedPreviewError(ReaderError):
    status = 415


class UnreadableFileError(ReaderError):
    status = 422


def _mime_for(row: dict[str, Any], path: Path | None = None) -> str:
    mime = str(row.get("mime") or "").strip()
    if not mime:
        name = str(row.get("rel_path") or (path.name if path is not None else ""))
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return mime


def _preview_kind(row: dict[str, Any]) -> str:
    rel_path = str(row.get("rel_path") or "")
    suffix = Path(rel_path).suffix.lower()
    mime = _mime_for(row)
    if suffix == ".multae":
        return "document"
    if mime == "application/pdf" or suffix == ".pdf":
        return "pdf"
    if mime.startswith("image/") or suffix in _IMAGE_SUFFIXES:
        return "image"
    if mime.startswith("text/") or mime in _TEXT_MIMES or suffix in _TEXT_SUFFIXES:
        return "document"
    return "file"


def _public_file(row: dict[str, Any]) -> dict[str, Any]:
    rel_path = str(row.get("rel_path") or "")
    file_id = int(row["file_id"])
    title = str(row.get("original_name") or Path(rel_path).name or f"文件 #{file_id}")
    return {
        "file_id": file_id,
        "title": title,
        "path": rel_path,
        "mime": _mime_for(row),
        "preview": _preview_kind(row),
    }


def _relation_id(row: dict[str, Any]) -> int | None:
    value = row.get("rel")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _public_tag(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "tag_id": int(row["tag_id"]),
        "tag_name": str(row.get("tag_name") or ""),
        "tag_info": str(row.get("tag_info") or ""),
        "is_relation": bool(row.get("is_relation", False)),
    }


def _public_tag_detail(row: dict[str, Any]) -> dict[str, Any]:
    flags = [bool(row.get(key, False)) for key in ("transitive", "reflexive", "is_symmetric")]
    result = _public_tag(row)
    result.update(
        {
            "transitive": flags[0],
            "reflexive": flags[1],
            "is_symmetric": flags[2],
            "is_relation": bool(row.get("is_relation", False)) or any(flags),
        }
    )
    return result


def _public_file_edge(row: dict[str, Any]) -> dict[str, Any]:
    file_id = int(row["other_id"])
    title = row.get("other_name") or Path(str(row.get("other_path") or "")).name
    return {
        "relation_id": _relation_id(row),
        "relation": str(row.get("rel_name") or ""),
        "file_id": file_id,
        "title": str(title or f"文件 #{file_id}"),
    }


def _public_tag_edge(row: dict[str, Any]) -> dict[str, Any]:
    tag_id = int(row["other_id"])
    return {
        "relation_id": _relation_id(row),
        "relation": str(row.get("rel_name") or ""),
        "tag_id": tag_id,
        "name": str(row.get("other_name") or f"标签 #{tag_id}"),
    }


def _public_pair(row: dict[str, Any], kind: str) -> dict[str, Any]:
    return {
        f"{kind}_id": int(row[f"src_id"]),
        f"{kind}_name": str(row.get(f"src_name") or ""),
        "dst_id": int(row["dst_id"]),
        "dst_name": str(row.get("dst_name") or ""),
    }


def _is_text_mime(mime: str) -> bool:
    return mime.startswith("text/") or mime in _TEXT_MIMES


@contextmanager
def _open_multae(path: Path) -> Iterator[multae.MultaeReader]:
    try:
        reader = multae.MultaeReader(path)
    except Exception as exc:
        raise UnreadableFileError(f"无法解析 .multae 文件：{exc}") from exc
    try:
        yield reader
    finally:
        try:
            reader.close()
        except Exception as exc:  # Keep the response path alive; report cleanup failures.
            print(f"读取器关闭失败：{exc}", file=sys.stderr)


def _read_multae(path: Path) -> tuple[str, dict[int, tuple[str, bytes | None]]]:
    """Return presentation-syntax Markdown and media metadata for one file."""

    with _open_multae(path) as reader:
        is_v1 = getattr(reader, "version", 0) == multae.VERSION_V1
        body_parts: list[str] = []
        embeds: dict[int, tuple[str, bytes | None]] = {}
        for packet in reader.packets:
            fmt = reader.format_of(packet) or "application/octet-stream"
            role = reader.role_of(packet)
            if is_v1:
                is_body = packet.packet_id == 1
            else:
                is_body = _is_text_mime(fmt) and role not in ("attachment", "media")
            if is_body:
                try:
                    body_parts.append(reader.read_packet(packet.packet_id).decode("utf-8"))
                except UnicodeDecodeError as exc:
                    raise UnreadableFileError("multae 正文不是 UTF-8") from exc
                continue
            data: bytes | None = None
            if not fmt.startswith(("image/", "video/", "audio/")):
                if packet.length <= MAX_INLINE_ATTACHMENT_BYTES:
                    data = reader.read_packet(packet.packet_id)
            embeds[packet.packet_id] = (fmt, data)
        text = "".join(body_parts)
        if len(text.encode("utf-8")) > MAX_TEXT_BYTES:
            raise FileTooLargeError("正文超过 8 MB，暂不支持内嵌阅读")
        return text, embeds


def _inject_reader_head(document: str) -> str:
    if "</head>" in document:
        return document.replace("</head>", _READER_HEAD + "</head>", 1)
    return _READER_HEAD + document


class WebReader:
    """Read-only facade over the service layer plus static asset metadata."""

    def __init__(
        self,
        *,
        connect: Callable[[], Any] | None = None,
        static_root: str | Path | None = None,
    ) -> None:
        self._connect = connect or db.connect
        self.static_root = (
            Path(static_root).resolve()
            if static_root is not None
            else (Path(__file__).resolve().parent / "web").resolve()
        )

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        with self._connect() as conn:
            yield conn

    def library(self) -> dict[str, int]:
        with self._connection() as conn:
            return {str(key): int(value) for key, value in service.library_counts(conn).items()}

    def files(self) -> list[dict[str, Any]]:
        with self._connection() as conn:
            return [_public_file(row) for row in service.list_files(conn)]

    def tags(self) -> list[dict[str, Any]]:
        with self._connection() as conn:
            return [_public_tag(row) for row in service.list_tags(conn)]

    def file_detail(self, file_id: int) -> dict[str, Any]:
        with self._connection() as conn:
            page = service.file_page(conn, file_id)
        if page is None:
            raise NotFoundError("未找到文件")
        return {
            "file": _public_file(page["file"]),
            "tags": [_public_tag(row) for row in page["tags"]],
            "edges_out": [_public_file_edge(row) for row in page["edges_out"]],
            "edges_in": [_public_file_edge(row) for row in page["edges_in"]],
        }

    def tag_detail(self, tag_id: int) -> dict[str, Any]:
        with self._connection() as conn:
            page = service.tag_page(conn, tag_id)
        if page is None:
            raise NotFoundError("未找到标签")
        return {
            "tag": _public_tag_detail(page["tag"]),
            "files": [_public_file(row) for row in page["files"]],
            "edges_out": [_public_tag_edge(row) for row in page["edges_out"]],
            "edges_in": [_public_tag_edge(row) for row in page["edges_in"]],
            "rel_tag_edges": [_public_pair(row, "src") for row in page["rel_tag_edges"]],
            "rel_file_edges": [_public_pair(row, "src") for row in page["rel_file_edges"]],
        }

    def search(self, query: str, *, limit: int = 200) -> dict[str, Any]:
        query = query.strip()
        if not query:
            return {"query": "", "files": [], "tags": []}
        with self._connection() as conn:
            result = service.basic_search(conn, query, limit=limit)
        return {
            "query": query,
            "files": [_public_file(row) for row in result["files"]],
            "tags": [_public_tag(row) for row in result["tags"]],
        }

    def _file_path(self, file_id: int) -> tuple[dict[str, Any], Path]:
        with self._connection() as conn:
            page = service.file_page(conn, file_id)
        if page is None:
            raise NotFoundError("未找到文件")
        row = page["file"]
        root_key = str(row.get("root_key") or "")
        rel_path = str(row.get("rel_path") or "")
        if not root_key or not rel_path:
            raise NotFoundError("文件路径不完整")
        path = Path(root_key) / rel_path
        if not path.is_file():
            raise NotFoundError("文件不存在或已被移动")
        return row, path

    def raw_file(self, file_id: int) -> tuple[Path, str, str]:
        row, path = self._file_path(file_id)
        return path, _mime_for(row, path), path.name

    def content(self, file_id: int) -> str:
        row, path = self._file_path(file_id)
        if _preview_kind(row) != "document":
            raise UnsupportedPreviewError("此文件不支持内嵌阅读")
        if path.suffix.lower() == ".multae":
            text, embeds = _read_multae(path)
        else:
            if path.stat().st_size > MAX_TEXT_BYTES:
                raise FileTooLargeError("文件超过 8 MB，暂不支持内嵌阅读")
            text = path.read_text(encoding="utf-8", errors="replace")
            embeds = {}
        with self._connection() as conn:
            file_refs = self._file_refs(conn, text, file_id)
        document = markdown_render.render_document(
            text,
            embeds=embeds,
            file_refs=file_refs,
            media_url=lambda packet_id, _mime: f"/api/files/{file_id}/media/{packet_id}",
        )
        return _inject_reader_head(document)

    def media(self, file_id: int, packet_id: int) -> tuple[bytes, str]:
        _, path = self._file_path(file_id)
        if path.suffix.lower() != ".multae":
            raise NotFoundError("该文件没有可读取的媒体")
        with _open_multae(path) as reader:
            packet = next((item for item in reader.packets if item.packet_id == packet_id), None)
            if packet is None:
                raise NotFoundError("未找到媒体")
            fmt = reader.format_of(packet) or "application/octet-stream"
            role = reader.role_of(packet)
            is_v1 = getattr(reader, "version", 0) == multae.VERSION_V1
            if is_v1:
                is_body = packet.packet_id == 1
            else:
                is_body = _is_text_mime(fmt) and role not in ("attachment", "media")
            if is_body:
                raise NotFoundError("未找到媒体")
            if packet.length > MAX_MEDIA_BYTES:
                raise FileTooLargeError("媒体超过 64 MB，暂不支持")
            data = reader.read_packet(packet_id)
            return data, fmt

    def _file_refs(
        self,
        conn: Any,
        text: str,
        excluding_file_id: int,
    ) -> dict[int, tuple[str, str, int]]:
        ids = sorted({int(match.group(1)) for match in FILE_REF_RE.finditer(text)})
        ids = [file_id for file_id in ids if file_id != excluding_file_id]
        if not ids:
            return {}
        rows = db.rows(
            conn,
            """
            select file_id, root_key, rel_path, original_name, mime
            from category.file
            where file_id = any(%s)
            """,
            (ids,),
        )
        refs: dict[int, tuple[str, str, int]] = {}
        for row in rows:
            path = Path(str(row.get("root_key") or "")) / str(row.get("rel_path") or "")
            try:
                size = path.stat().st_size
            except OSError:
                continue
            title = str(row.get("original_name") or Path(str(row.get("rel_path") or "")).name)
            refs[int(row["file_id"])] = (title, _mime_for(row, path), size)
        return refs


class ReaderHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler: type[BaseHTTPRequestHandler],
        *,
        reader: WebReader,
    ) -> None:
        self.reader = reader
        super().__init__(server_address, handler)


def _content_disposition(disposition: str, filename: str) -> str:
    fallback = "".join(
        char if 32 <= ord(char) < 127 and char not in '"\\' else "_" for char in filename
    ) or "download"
    encoded = quote(filename, safe="")
    return f'{disposition}; filename="{fallback}"; filename*=UTF-8\'\'{encoded}'


def _query_value(query: dict[str, list[str]], key: str, default: str = "") -> str:
    values = query.get(key)
    return values[0] if values else default


class ReaderRequestHandler(BaseHTTPRequestHandler):
    server: ReaderHTTPServer
    protocol_version = "HTTP/1.1"
    server_version = "CategoryReader/0.1"

    def do_GET(self) -> None:
        self._dispatch(head=False)

    def do_HEAD(self) -> None:
        self._dispatch(head=True)

    def do_POST(self) -> None:
        self._method_not_allowed()

    def do_PUT(self) -> None:
        self._method_not_allowed()

    def do_PATCH(self) -> None:
        self._method_not_allowed()

    def do_DELETE(self) -> None:
        self._method_not_allowed()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _method_not_allowed(self) -> None:
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, *, head: bool) -> None:
        parsed = urlsplit(self.path)
        try:
            self._route(unquote(parsed.path), parse_qs(parsed.query), head=head)
        except ReaderError as exc:
            self._send_json(exc.status, {"error": exc.message}, head=head)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # Keep malformed requests from killing a worker.
            traceback.print_exc(file=sys.stderr)
            self._send_json(500, {"error": f"服务器内部错误：{exc}"}, head=head)

    def _route(self, path: str, query: dict[str, list[str]], *, head: bool) -> None:
        static = _STATIC_FILES.get(path)
        if static is not None:
            self._send_static(static[0], static[1], head=head)
            return
        if path == "/api/library":
            self._send_json(200, self.server.reader.library(), head=head)
            return
        if path == "/api/files":
            self._send_json(200, {"files": self.server.reader.files()}, head=head)
            return
        if path == "/api/tags":
            self._send_json(200, {"tags": self.server.reader.tags()}, head=head)
            return
        if path == "/api/search":
            raw_limit = _query_value(query, "limit", "200")
            try:
                limit = int(raw_limit)
            except ValueError as exc:
                raise BadRequestError("limit 必须是整数") from exc
            limit = max(1, min(limit, 200))
            self._send_json(
                200,
                self.server.reader.search(_query_value(query, "q"), limit=limit),
                head=head,
            )
            return

        match = re.fullmatch(r"/api/files/(\d+)", path)
        if match:
            self._send_json(200, self.server.reader.file_detail(int(match.group(1))), head=head)
            return
        match = re.fullmatch(r"/api/files/(\d+)/content", path)
        if match:
            document = self.server.reader.content(int(match.group(1)))
            self._send_bytes(
                200,
                document.encode("utf-8"),
                "text/html; charset=utf-8",
                head=head,
                headers={"Cache-Control": "no-store", "X-Frame-Options": "SAMEORIGIN"},
            )
            return
        match = re.fullmatch(r"/api/files/(\d+)/raw", path)
        if match:
            file_id = int(match.group(1))
            path_on_disk, mime, filename = self.server.reader.raw_file(file_id)
            download = _query_value(query, "download", "0") in {"1", "true", "yes"}
            if not download:
                row, _ = self.server.reader._file_path(file_id)
                download = _preview_kind(row) == "file"
            self._send_file(
                path_on_disk,
                mime,
                filename,
                head=head,
                attachment=download,
            )
            return
        match = re.fullmatch(r"/api/files/(\d+)/media/(\d+)", path)
        if match:
            data, mime = self.server.reader.media(int(match.group(1)), int(match.group(2)))
            self._send_bytes(
                200,
                data,
                mime,
                head=head,
                headers={"Cache-Control": "private, max-age=3600"},
            )
            return
        match = re.fullmatch(r"/api/tags/(\d+)", path)
        if match:
            self._send_json(200, self.server.reader.tag_detail(int(match.group(1))), head=head)
            return
        if path.startswith("/api/"):
            raise NotFoundError("接口不存在")
        raise NotFoundError("页面不存在")

    def _send_static(self, relative: str, content_type: str, *, head: bool) -> None:
        path = (self.server.reader.static_root / relative).resolve()
        try:
            path.relative_to(self.server.reader.static_root)
        except ValueError as exc:
            raise NotFoundError("页面不存在") from exc
        if not path.is_file():
            raise NotFoundError("页面不存在")
        cache = "no-cache" if relative in {
            "index.html",
            "service-worker.js",
            "manifest.webmanifest",
            "app.js",
            "styles.css",
        } else "public, max-age=300"
        self._send_bytes(
            200,
            path.read_bytes(),
            content_type,
            head=head,
            headers={"Cache-Control": cache},
        )

    def _send_file(
        self,
        path: Path,
        mime: str,
        filename: str,
        *,
        head: bool,
        attachment: bool,
    ) -> None:
        try:
            size = path.stat().st_size
            handle = path.open("rb")
        except OSError as exc:
            raise NotFoundError("文件不存在或已被移动") from exc
        disposition = "attachment" if attachment else "inline"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", _content_disposition(disposition, filename))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "private, max-age=300")
        self.end_headers()
        if head:
            handle.close()
            return
        with handle:
            shutil.copyfileobj(handle, self.wfile, 64 * 1024)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        head: bool,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _send_json(self, status: int, payload: Any, *, head: bool) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            head=head,
            headers={"Cache-Control": "no-store"},
        )


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    reader: WebReader | None = None,
    static_root: str | Path | None = None,
) -> ReaderHTTPServer:
    """Create a threaded read-only HTTP server bound to ``host:port``."""
    if reader is None:
        reader = WebReader(static_root=static_root)
    return ReaderHTTPServer((host, port), ReaderRequestHandler, reader=reader)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve a read-only browser/PWA reader for the local Category library."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    server = create_server(args.host, args.port)
    host, port = server.server_address[:2]
    print(f"Category reader: http://{host}:{port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
