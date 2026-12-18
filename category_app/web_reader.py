"""Web/PWA reader, owner editor and account/ACL API over the library.

The desktop remains the owner's native editor.  The browser can read the
resources the current viewer is allowed to read; the library owner can also
edit existing UTF-8 text files online and manage reader accounts, groups and
the public/group visibility of files and tags.  The API is served from the same
process as the static web shell; rendered Markdown keeps the desktop renderer's
local KaTeX support.

Run with::

    python -m category_app.web_reader --port 8765

The first owner is created from the browser on loopback or with
``python -m category_app.accounts init-owner``.  Session cookies are HttpOnly,
SameSite=Lax and stored hashed in PostgreSQL.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import mimetypes
import os
import re
import shutil
import sys
import traceback
from contextlib import contextmanager
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, quote, unquote, urlsplit

import multae

from . import accounts, db, markdown_render, operations, service, text_edit, theme
from .migrate import apply_migrations
from .special_tokens import FILE_REF_RE

MAX_TEXT_BYTES = text_edit.MAX_TEXT_BYTES
MAX_MEDIA_BYTES = 64 * 1024 * 1024
MAX_INLINE_ATTACHMENT_BYTES = 1024 * 1024
MAX_JSON_BYTES = 64 * 1024
# JSON escaping can expand control characters up to six bytes per input byte;
# the edit endpoint decodes its payload and then enforces MAX_TEXT_BYTES.
MAX_EDIT_JSON_BYTES = 6 * MAX_TEXT_BYTES + 64 * 1024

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
  body {
    margin: 0;
    padding: 26px 34px;
    color: var(--cat-ink);
    background: var(--cat-surface);
    line-height: 1.78;
    -webkit-font-smoothing: antialiased;
    text-rendering: optimizeLegibility;
  }
  article { max-width: 900px; }
  article > * { content-visibility: visible; }
  ::selection { background: var(--cat-selection); }
  h1, h2, h3, h4 {
    color: var(--cat-ink);
    font-family: "Noto Serif CJK SC", "Source Han Serif SC", "Songti SC", Georgia, "Times New Roman", serif;
    letter-spacing: -0.015em;
  }
  h1 { margin-top: 0.1em; font-size: 1.85em; border-bottom-color: var(--cat-line); }
  h2 { font-size: 1.45em; border-bottom: 1px solid var(--cat-line); padding-bottom: 0.18em; }
  h3 { font-size: 1.2em; }
  a { color: var(--cat-accent-strong); text-decoration-color: var(--cat-accent); text-underline-offset: 2px; }
  a:hover { color: var(--cat-accent); text-decoration-color: currentColor; }
  blockquote {
    margin: 1.1em 0;
    padding: 0.35em 1.1em;
    color: var(--cat-ink-soft);
    border-left: 3px solid var(--cat-gold);
    border-radius: 0 8px 8px 0;
    background: var(--cat-surface-muted);
  }
  code { background: var(--cat-code-bg); color: var(--cat-ink-soft); border-radius: 4px; }
  pre { background: var(--cat-code-bg); }
  .code-block { margin: 1em 0; border-color: var(--cat-line); border-radius: 10px; background: var(--cat-code-bg); }
  .code-block pre { background: transparent; }
  .code-lang { color: var(--cat-muted); }
  .copy-code { border-color: var(--cat-line-strong); background: var(--cat-surface); }
  th, td { border-color: var(--cat-line); }
  th { background: var(--cat-surface-muted); }
  hr { margin: 2em 0; border: 0; border-top: 1px solid var(--cat-line); }
  img { content-visibility: visible; border-radius: 8px; }
  .multae-embed-figure { margin: 1.2em 0; user-select: text; }
  .multae-embed-video, .multae-embed-image { border-radius: 10px; }
  .category-file-card {
    margin: 0.35em 0;
    padding: 8px 11px;
    border-color: var(--cat-line);
    border-radius: 9px;
    background: var(--cat-surface-muted);
  }
  .category-file-card:hover { background: var(--cat-accent-soft); border-color: var(--cat-accent); }
  .category-file-card:focus { outline: 2px solid var(--cat-gold); outline-offset: 2px; }
  .category-file-title { color: var(--cat-ink); }
  .category-file-meta { color: var(--cat-muted); }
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


class EditConflictError(ReaderError):
    status = 409


class FileTooLargeError(ReaderError):
    status = 413


class UnsupportedPreviewError(ReaderError):
    status = 415


class UnreadableFileError(ReaderError):
    status = 422


class PayloadTooLargeError(ReaderError):
    status = 413


def _mime_for(row: dict[str, Any], path: Path | None = None) -> str:
    mime = str(row.get("mime") or "").strip()
    if not mime:
        name = str(row.get("rel_path") or (path.name if path is not None else ""))
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return mime


def _text_content_type(mime: str) -> str:
    if "charset=" in mime.lower():
        return mime
    base = mime.split(";", 1)[0].strip().lower()
    if base.startswith("text/") or base in _TEXT_MIMES:
        return f"{mime}; charset=utf-8"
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


def _visible_files(rows: list[dict[str, Any]], access: accounts.AccessContext) -> list[dict[str, Any]]:
    return [row for row in rows if access.can_read_file(int(row["file_id"]))]


def _visible_tags(rows: list[dict[str, Any]], access: accounts.AccessContext) -> list[dict[str, Any]]:
    return [row for row in rows if access.can_read_tag(int(row["tag_id"]))]


def _visible_file_edges(
    rows: list[dict[str, Any]],
    access: accounts.AccessContext,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        if not access.can_read_file(int(row["other_id"])):
            continue
        relation_id = _relation_id(row)
        if relation_id is None or not access.can_read_tag(relation_id):
            continue
        result.append(row)
    return result


def _visible_tag_edges(
    rows: list[dict[str, Any]],
    access: accounts.AccessContext,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        if not access.can_read_tag(int(row["other_id"])):
            continue
        relation_id = _relation_id(row)
        if relation_id is None or not access.can_read_tag(relation_id):
            continue
        result.append(row)
    return result


def _visible_tag_pairs(
    rows: list[dict[str, Any]],
    access: accounts.AccessContext,
) -> list[dict[str, Any]]:
    return [
        row
        for row in rows
        if access.can_read_tag(int(row["src_id"])) and access.can_read_tag(int(row["dst_id"]))
    ]


def _visible_file_pairs(
    rows: list[dict[str, Any]],
    access: accounts.AccessContext,
) -> list[dict[str, Any]]:
    return [
        row
        for row in rows
        if access.can_read_file(int(row["src_id"])) and access.can_read_file(int(row["dst_id"]))
    ]


def _public_viewer(viewer: accounts.Viewer) -> dict[str, Any] | None:
    if not viewer.authenticated:
        return None
    return {
        "account_id": viewer.account_id,
        "username": viewer.username,
        "display_name": viewer.display_name,
        "is_owner": viewer.is_owner,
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


def _apply_page_theme(document: str, mode: str) -> str:
    """Stamp the resolved theme on the PWA shell and its browser chrome."""
    resolved = theme.resolve_mode(mode)
    palette = theme.palette(resolved)
    theme_color = palette["paper"] if resolved == theme.THEME_DARK else palette["accent"]
    document = re.sub(
        r"<html\b([^>]*)>",
        lambda match: f'<html{match.group(1)} data-theme="{resolved}">',
        document,
        count=1,
    )
    return re.sub(
        r'(<meta name="theme-color" content=")[^"]*(")',
        lambda match: match.group(1) + theme_color + match.group(2),
        document,
        count=1,
    )


class WebReader:
    """Reader and permission-management facade over the service layer."""

    def __init__(
        self,
        *,
        connect: Callable[[], Any] | None = None,
        static_root: str | Path | None = None,
        theme_mode: str | Callable[[], str] = theme.THEME_DEFAULT,
    ) -> None:
        self._connect = connect or db.connect
        self._theme_mode = theme_mode
        self.static_root = (
            Path(static_root).resolve()
            if static_root is not None
            else (Path(__file__).resolve().parent / "web").resolve()
        )

    def theme_mode(self) -> str:
        raw = self._theme_mode() if callable(self._theme_mode) else self._theme_mode
        return theme.resolve_mode(raw)

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        with self._connect() as conn:
            yield conn

    def _access(self, conn: Any, viewer: accounts.Viewer) -> accounts.AccessContext:
        return accounts.load_access(conn, viewer)

    @staticmethod
    def _require_owner(viewer: accounts.Viewer) -> None:
        if not viewer.authenticated:
            raise accounts.AuthenticationError("请先登录")
        accounts.require_owner(viewer)

    def session_viewer(self, token: str | None) -> accounts.Viewer:
        if not token:
            return accounts.ANONYMOUS
        with self._connection() as conn:
            return accounts.session_viewer(conn, token)

    def auth_status(self, viewer: accounts.Viewer = accounts.ANONYMOUS) -> dict[str, Any]:
        with self._connection() as conn:
            setup_required = accounts.setup_required(conn)
        return {
            "setup_required": setup_required,
            "authenticated": viewer.authenticated,
            "viewer": _public_viewer(viewer),
        }

    def setup_owner(
        self,
        username: str,
        password: str,
        display_name: str = "",
    ) -> tuple[str, accounts.Viewer]:
        return operations.initialize_owner(username, password, display_name)

    def login(
        self,
        username: str,
        password: str,
    ) -> tuple[str, accounts.Viewer] | None:
        return operations.login_account(username, password)

    def logout(self, token: str | None) -> None:
        operations.logout_account(token)

    def admin_overview(self, viewer: accounts.Viewer) -> dict[str, Any]:
        self._require_owner(viewer)
        with self._connection() as conn:
            accounts_rows = accounts.list_accounts(conn)
            groups = accounts.list_groups(conn)
            files = []
            for row in service.list_files(conn):
                item = _public_file(row)
                item["permissions"] = accounts.get_file_acl(conn, item["file_id"])
                files.append(item)
            tags = []
            for row in service.list_tags(conn):
                item = _public_tag_detail(row)
                item["permissions"] = accounts.get_tag_acl(conn, item["tag_id"])
                tags.append(item)
        return {
            "accounts": accounts_rows,
            "groups": groups,
            "files": files,
            "tags": tags,
        }

    def create_account(
        self,
        viewer: accounts.Viewer,
        username: str,
        password: str,
        display_name: str = "",
    ) -> dict[str, Any]:
        self._require_owner(viewer)
        return operations.create_reader_account(username, password, display_name)

    def create_group(
        self,
        viewer: accounts.Viewer,
        group_name: str,
        member_ids: list[int] | tuple[int, ...] = (),
    ) -> dict[str, Any]:
        self._require_owner(viewer)
        return operations.create_account_group(
            group_name,
            viewer.account_id,
            member_ids,
        )

    def set_group_member(
        self,
        viewer: accounts.Viewer,
        group_id: int,
        account_id: int,
        present: bool,
    ) -> dict[str, Any]:
        self._require_owner(viewer)
        return operations.set_account_group_member(group_id, account_id, present)

    def set_file_acl(
        self,
        viewer: accounts.Viewer,
        file_id: int,
        *,
        read_scope: str,
        read_group_id: int | None = None,
        download_scope: str,
        download_group_id: int | None = None,
    ) -> dict[str, Any]:
        self._require_owner(viewer)
        return operations.update_file_acl(
            file_id,
            read_scope=read_scope,
            read_group_id=read_group_id,
            download_scope=download_scope,
            download_group_id=download_group_id,
            updated_by=viewer.account_id,
        )

    def set_tag_acl(
        self,
        viewer: accounts.Viewer,
        tag_id: int,
        *,
        read_scope: str,
        read_group_id: int | None = None,
    ) -> dict[str, Any]:
        self._require_owner(viewer)
        return operations.update_tag_acl(
            tag_id,
            read_scope=read_scope,
            read_group_id=read_group_id,
            updated_by=viewer.account_id,
        )

    @staticmethod
    def _visible_counts(
        conn: Any,
        access: accounts.AccessContext,
    ) -> dict[str, int]:
        file_ids = sorted(access.file_ids)
        tag_ids = sorted(access.tag_ids)
        relations = 0
        if file_ids and tag_ids:
            relations += int(
                db.scalar(
                    conn,
                    """
                    select count(*) from category.file_rel
                    where src = any(%s::bigint[])
                      and dst = any(%s::bigint[])
                      and rel = any(%s::bigint[])
                    """,
                    (file_ids, file_ids, tag_ids),
                )
                or 0
            )
        if tag_ids:
            relations += int(
                db.scalar(
                    conn,
                    """
                    select count(*) from category.tag_rel
                    where src = any(%s::bigint[])
                      and dst = any(%s::bigint[])
                      and rel = any(%s::bigint[])
                    """,
                    (tag_ids, tag_ids, tag_ids),
                )
                or 0
            )
        return {"files": len(file_ids), "tags": len(tag_ids), "relations": relations}

    def library(self, viewer: accounts.Viewer = accounts.ANONYMOUS) -> dict[str, int]:
        with self._connection() as conn:
            access = self._access(conn, viewer)
            if access.is_owner:
                return {str(key): int(value) for key, value in service.library_counts(conn).items()}
            return self._visible_counts(conn, access)

    def files(self, viewer: accounts.Viewer = accounts.ANONYMOUS) -> list[dict[str, Any]]:
        with self._connection() as conn:
            access = self._access(conn, viewer)
            rows = service.list_files(conn)
            return [_public_file(row) for row in _visible_files(rows, access)]

    def tags(self, viewer: accounts.Viewer = accounts.ANONYMOUS) -> list[dict[str, Any]]:
        with self._connection() as conn:
            access = self._access(conn, viewer)
            rows = service.list_tags(conn)
            return [_public_tag(row) for row in _visible_tags(rows, access)]

    def file_detail(
        self,
        file_id: int,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> dict[str, Any]:
        with self._connection() as conn:
            access = self._access(conn, viewer)
            page = service.file_page(conn, file_id) if access.can_read_file(file_id) else None
        if page is None:
            raise NotFoundError("未找到文件")
        result = {
            "file": _public_file(page["file"]),
            "tags": [_public_tag(row) for row in _visible_tags(page["tags"], access)],
            "edges_out": [
                _public_file_edge(row)
                for row in _visible_file_edges(page["edges_out"], access)
            ],
            "edges_in": [
                _public_file_edge(row)
                for row in _visible_file_edges(page["edges_in"], access)
            ],
            "can_download": access.can_download(file_id),
            "can_edit": viewer.is_owner and text_edit.is_editable_text(page["file"]),
        }
        if viewer.is_owner:
            with self._connection() as conn:
                result["permissions"] = accounts.get_file_acl(conn, file_id)
        return result

    def tag_detail(
        self,
        tag_id: int,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> dict[str, Any]:
        with self._connection() as conn:
            access = self._access(conn, viewer)
            page = service.tag_page(conn, tag_id) if access.can_read_tag(tag_id) else None
        if page is None:
            raise NotFoundError("未找到标签")
        result = {
            "tag": _public_tag_detail(page["tag"]),
            "files": [
                _public_file(row) for row in _visible_files(page["files"], access)
            ],
            "edges_out": [
                _public_tag_edge(row)
                for row in _visible_tag_edges(page["edges_out"], access)
            ],
            "edges_in": [
                _public_tag_edge(row)
                for row in _visible_tag_edges(page["edges_in"], access)
            ],
            "rel_tag_edges": [
                _public_pair(row, "src")
                for row in _visible_tag_pairs(page["rel_tag_edges"], access)
            ],
            "rel_file_edges": [
                _public_pair(row, "src")
                for row in _visible_file_pairs(page["rel_file_edges"], access)
            ],
        }
        if viewer.is_owner:
            with self._connection() as conn:
                result["permissions"] = accounts.get_tag_acl(conn, tag_id)
        return result

    def search(
        self,
        query: str,
        *,
        limit: int = 200,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> dict[str, Any]:
        query = query.strip()
        if not query:
            return {"query": "", "files": [], "tags": []}
        with self._connection() as conn:
            access = self._access(conn, viewer)
            if access.is_owner:
                result = service.basic_search(conn, query, limit=limit)
            else:
                result = service.basic_search(
                    conn,
                    query,
                    limit=limit,
                    file_ids=access.file_ids,
                    tag_ids=access.tag_ids,
                )
        return {
            "query": query,
            "files": [_public_file(row) for row in result["files"]],
            "tags": [_public_tag(row) for row in result["tags"]],
        }

    def edit_source(
        self,
        file_id: int,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> dict[str, Any]:
        self._require_owner(viewer)
        try:
            result = operations.read_text_edit(file_id)
        except FileNotFoundError as exc:
            raise NotFoundError(str(exc) or "未找到文件") from exc
        except text_edit.NotEditableError as exc:
            raise UnsupportedPreviewError(str(exc)) from exc
        except text_edit.TextFileTooLargeError as exc:
            raise FileTooLargeError(str(exc)) from exc
        except text_edit.TextEncodingError as exc:
            raise UnreadableFileError(str(exc)) from exc
        except text_edit.TextReadError as exc:
            raise UnreadableFileError(str(exc)) from exc
        except text_edit.TextEditError as exc:
            raise ReaderError(str(exc)) from exc
        return {
            "file": _public_file(result["file"]),
            "content": result["content"],
            "sha256": result["sha256"],
            "size": result["size"],
        }

    def save_source(
        self,
        file_id: int,
        content: Any,
        base_sha256: Any,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> dict[str, Any]:
        self._require_owner(viewer)
        try:
            result = operations.save_text_edit(file_id, content, base_sha256)
        except FileNotFoundError as exc:
            raise NotFoundError(str(exc) or "未找到文件") from exc
        except text_edit.TextValidationError as exc:
            raise BadRequestError(str(exc)) from exc
        except text_edit.TextConflictError as exc:
            raise EditConflictError(str(exc)) from exc
        except text_edit.SelfReferenceError as exc:
            raise BadRequestError(str(exc)) from exc
        except text_edit.NotEditableError as exc:
            raise UnsupportedPreviewError(str(exc)) from exc
        except text_edit.TextFileTooLargeError as exc:
            raise FileTooLargeError(str(exc)) from exc
        except text_edit.TextEncodingError as exc:
            raise UnreadableFileError(str(exc)) from exc
        except text_edit.TextReadError as exc:
            raise UnreadableFileError(str(exc)) from exc
        except text_edit.TextWriteError as exc:
            raise ReaderError(str(exc)) from exc
        except text_edit.TextEditError as exc:
            raise ReaderError(str(exc)) from exc
        return {
            "file": _public_file(result["file"]),
            "sha256": result["sha256"],
            "size": result["size"],
            "changed": result["changed"],
            "snapshot": result["snapshot"],
        }

    def _file_path(
        self,
        file_id: int,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> tuple[dict[str, Any], Path, accounts.AccessContext]:
        with self._connection() as conn:
            access = self._access(conn, viewer)
            page = service.file_page(conn, file_id) if access.can_read_file(file_id) else None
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
        return row, path, access

    def raw_file(
        self,
        file_id: int,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> tuple[Path, str, str, bool, str]:
        row, path, access = self._file_path(file_id, viewer)
        return (
            path,
            _mime_for(row, path),
            path.name,
            access.can_download(file_id),
            _preview_kind(row),
        )

    def content(
        self,
        file_id: int,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> str:
        row, path, access = self._file_path(file_id, viewer)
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
            file_refs = self._file_refs(conn, text, file_id, access)
        document = markdown_render.render_document(
            text,
            embeds=embeds,
            file_refs=file_refs,
            media_url=lambda packet_id, _mime: f"/api/files/{file_id}/media/{packet_id}",
            theme_mode=self.theme_mode(),
        )
        return _inject_reader_head(document)

    def media(
        self,
        file_id: int,
        packet_id: int,
        viewer: accounts.Viewer = accounts.ANONYMOUS,
    ) -> tuple[bytes, str]:
        _, path, _access = self._file_path(file_id, viewer)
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
        access: accounts.AccessContext,
    ) -> dict[int, tuple[str, str, int]]:
        ids = sorted({int(match.group(1)) for match in FILE_REF_RE.finditer(text)})
        ids = [
            file_id
            for file_id in ids
            if file_id != excluding_file_id and access.can_read_file(file_id)
        ]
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
        self._dispatch(head=False, post=True)

    def do_PUT(self) -> None:
        self._method_not_allowed()

    def do_PATCH(self) -> None:
        self._method_not_allowed()

    def do_DELETE(self) -> None:
        self._method_not_allowed()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _method_not_allowed(self) -> None:
        self.close_connection = True
        self.send_response(405)
        self.send_header("Allow", "GET, HEAD")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _dispatch(self, *, head: bool, post: bool = False) -> None:
        parsed = urlsplit(self.path)
        try:
            if post:
                self._route_post(unquote(parsed.path))
            else:
                self._route(unquote(parsed.path), parse_qs(parsed.query), head=head)
        except accounts.AccountError as exc:
            self._send_json(exc.status, {"error": exc.message}, head=head)
        except ReaderError as exc:
            self._send_json(exc.status, {"error": exc.message}, head=head)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # Keep malformed requests from killing a worker.
            traceback.print_exc(file=sys.stderr)
            self._send_json(500, {"error": f"服务器内部错误：{exc}"}, head=head)

    def _setup_allowed(self) -> bool:
        override = os.environ.get("CATEGORY_ALLOW_REMOTE_SETUP", "").strip().lower()
        if override in {"1", "true", "yes", "on"}:
            return True
        address = str(self.client_address[0]) if self.client_address else ""
        try:
            return ipaddress.ip_address(address).is_loopback
        except ValueError:
            return False

    def _cookie(self, name: str) -> str | None:
        raw_cookie = self.headers.get("Cookie", "")
        if not raw_cookie:
            return None
        jar = SimpleCookie()
        try:
            jar.load(raw_cookie)
        except CookieError:
            return None
        morsel = jar.get(name)
        return morsel.value if morsel is not None else None

    def _session_token(self) -> str | None:
        return self._cookie(accounts.SESSION_COOKIE)

    def _current_viewer(self) -> accounts.Viewer:
        return self.server.reader.session_viewer(self._session_token())

    def _session_cookie(self, token: str, *, clear: bool = False) -> str:
        parts = [
            f"{accounts.SESSION_COOKIE}={'' if clear else token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
        ]
        parts.append("Max-Age=0" if clear else f"Max-Age={accounts.SESSION_TTL_SECONDS}")
        proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        if proto == "https":
            parts.append("Secure")
        return "; ".join(parts)

    def _read_json(self, *, limit: int = MAX_JSON_BYTES) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            if self.headers.get("Transfer-Encoding"):
                self.close_connection = True
                raise BadRequestError("不支持分块请求")
            return {}
        try:
            length = int(raw_length)
        except ValueError as exc:
            self.close_connection = True
            raise BadRequestError("Content-Length 无效") from exc
        if length < 0:
            self.close_connection = True
            raise BadRequestError("Content-Length 无效")
        if length > limit:
            self.close_connection = True
            raise PayloadTooLargeError("请求体过大")
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BadRequestError("请求体不是有效 JSON") from exc
        if not isinstance(data, dict):
            raise BadRequestError("请求体必须是 JSON 对象")
        return data

    def _route(self, path: str, query: dict[str, list[str]], *, head: bool) -> None:
        static = _STATIC_FILES.get(path)
        if static is not None:
            self._send_static(static[0], static[1], head=head)
            return
        if not path.startswith("/api/"):
            raise NotFoundError("页面不存在")
        viewer = self._current_viewer()
        if path == "/api/auth/status":
            self._send_json(200, self.server.reader.auth_status(viewer), head=head)
            return
        if path == "/api/library":
            self._send_json(200, self.server.reader.library(viewer), head=head)
            return
        if path == "/api/files":
            self._send_json(200, {"files": self.server.reader.files(viewer)}, head=head)
            return
        if path == "/api/tags":
            self._send_json(200, {"tags": self.server.reader.tags(viewer)}, head=head)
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
                self.server.reader.search(
                    _query_value(query, "q"),
                    limit=limit,
                    viewer=viewer,
                ),
                head=head,
            )
            return
        if path == "/api/admin":
            self._send_json(200, self.server.reader.admin_overview(viewer), head=head)
            return

        match = re.fullmatch(r"/api/files/(\d+)", path)
        if match:
            self._send_json(
                200,
                self.server.reader.file_detail(int(match.group(1)), viewer),
                head=head,
            )
            return
        match = re.fullmatch(r"/api/files/(\d+)/edit", path)
        if match:
            self._send_json(
                200,
                self.server.reader.edit_source(int(match.group(1)), viewer),
                head=head,
            )
            return
        match = re.fullmatch(r"/api/files/(\d+)/content", path)
        if match:
            document = self.server.reader.content(int(match.group(1)), viewer)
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
            path_on_disk, mime, filename, can_download, preview = self.server.reader.raw_file(
                file_id,
                viewer,
            )
            requested_download = _query_value(query, "download", "0") in {"1", "true", "yes"}
            attachment = requested_download or preview == "file"
            if attachment and not can_download:
                raise accounts.AccessDeniedError("当前账户没有下载此文件的权限")
            self._send_file(
                path_on_disk,
                mime,
                filename,
                head=head,
                attachment=attachment,
            )
            return
        match = re.fullmatch(r"/api/files/(\d+)/media/(\d+)", path)
        if match:
            data, mime = self.server.reader.media(
                int(match.group(1)),
                int(match.group(2)),
                viewer,
            )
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
            self._send_json(
                200,
                self.server.reader.tag_detail(int(match.group(1)), viewer),
                head=head,
            )
            return
        raise NotFoundError("接口不存在")

    def _route_post(self, path: str) -> None:
        edit_match = re.fullmatch(r"/api/files/(\d+)/edit", path)
        if edit_match:
            viewer = self._current_viewer()
            try:
                self.server.reader._require_owner(viewer)
            except accounts.AccountError:
                # The request body has not been consumed; do not keep this
                # connection alive after rejecting a possibly large payload.
                self.close_connection = True
                raise
            body = self._read_json(limit=MAX_EDIT_JSON_BYTES)
            result = self.server.reader.save_source(
                int(edit_match.group(1)),
                body.get("content"),
                body.get("base_sha256"),
                viewer,
            )
            self._send_json(200, result, head=False)
            return
        body = self._read_json()
        if path == "/api/auth/setup":
            if not self._setup_allowed():
                raise accounts.AccessDeniedError("首次初始化只能从本机完成")
            token, viewer = self.server.reader.setup_owner(
                body.get("username", ""),
                body.get("password", ""),
                body.get("display_name", ""),
            )
            self._send_json(
                200,
                {"viewer": _public_viewer(viewer)},
                head=False,
                cookies=[self._session_cookie(token)],
            )
            return
        if path == "/api/auth/login":
            result = self.server.reader.login(
                body.get("username", ""),
                body.get("password", ""),
            )
            if result is None:
                raise accounts.AuthenticationError("用户名或密码不正确")
            token, viewer = result
            self._send_json(
                200,
                {"viewer": _public_viewer(viewer)},
                head=False,
                cookies=[self._session_cookie(token)],
            )
            return
        if path == "/api/auth/logout":
            self.server.reader.logout(self._session_token())
            self._send_json(
                200,
                {"ok": True},
                head=False,
                cookies=[self._session_cookie("", clear=True)],
            )
            return

        viewer = self._current_viewer()
        if path == "/api/admin/accounts":
            account = self.server.reader.create_account(
                viewer,
                body.get("username", ""),
                body.get("password", ""),
                body.get("display_name", ""),
            )
            self._send_json(200, {"account": account}, head=False)
            return
        if path == "/api/admin/groups":
            member_ids = body.get("member_ids", [])
            if not isinstance(member_ids, list):
                raise BadRequestError("member_ids 必须是整数列表")
            group = self.server.reader.create_group(
                viewer,
                body.get("group_name", ""),
                member_ids,
            )
            self._send_json(200, {"group": group}, head=False)
            return
        match = re.fullmatch(r"/api/admin/groups/(\d+)/members", path)
        if match:
            present = body.get("present")
            if not isinstance(present, bool):
                raise BadRequestError("present 必须是布尔值")
            group = self.server.reader.set_group_member(
                viewer,
                int(match.group(1)),
                body.get("account_id"),
                present,
            )
            self._send_json(200, {"group": group}, head=False)
            return
        match = re.fullmatch(r"/api/files/(\d+)/acl", path)
        if match:
            permissions = self.server.reader.set_file_acl(
                viewer,
                int(match.group(1)),
                read_scope=body.get("read_scope"),
                read_group_id=body.get("read_group_id"),
                download_scope=body.get("download_scope"),
                download_group_id=body.get("download_group_id"),
            )
            self._send_json(200, {"permissions": permissions}, head=False)
            return
        match = re.fullmatch(r"/api/tags/(\d+)/acl", path)
        if match:
            permissions = self.server.reader.set_tag_acl(
                viewer,
                int(match.group(1)),
                read_scope=body.get("read_scope"),
                read_group_id=body.get("read_group_id"),
            )
            self._send_json(200, {"permissions": permissions}, head=False)
            return
        self._method_not_allowed()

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
        mode = self.server.reader.theme_mode()
        data = path.read_bytes()
        if relative == "index.html":
            data = _apply_page_theme(data.decode("utf-8"), mode).encode("utf-8")
        elif relative == "manifest.webmanifest":
            try:
                manifest = json.loads(data.decode("utf-8"))
            except (UnicodeError, ValueError):
                manifest = None
            if isinstance(manifest, dict):
                palette = theme.palette(mode)
                manifest["background_color"] = palette["paper"]
                manifest["theme_color"] = (
                    palette["paper"] if mode == theme.THEME_DARK else palette["accent"]
                )
                data = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            200,
            data,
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
        self.send_header("Content-Type", _text_content_type(mime))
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
        cookies: list[str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        for cookie in cookies or []:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        if not head:
            self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        payload: Any,
        *,
        head: bool,
        cookies: list[str] | None = None,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            head=head,
            headers={"Cache-Control": "no-store"},
            cookies=cookies,
        )


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    reader: WebReader | None = None,
    static_root: str | Path | None = None,
    theme_mode: str | Callable[[], str] = theme.THEME_DEFAULT,
) -> ReaderHTTPServer:
    """Create a threaded browser/PWA reading and owner-editing server."""
    if reader is None:
        reader = WebReader(static_root=static_root, theme_mode=theme_mode)
    return ReaderHTTPServer((host, port), ReaderRequestHandler, reader=reader)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve the browser/PWA reader, owner editor and account API for Category."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    try:
        with db.connect() as conn:
            apply_migrations(conn)
    except Exception as exc:
        print(f"Category reader: 数据库初始化失败：{exc}", file=sys.stderr)
        return 1
    server = create_server(args.host, args.port, theme_mode=theme.configured_mode)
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
