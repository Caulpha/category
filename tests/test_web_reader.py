"""Tests for the read-only web/PWA reader.

These tests deliberately avoid GTK and a live PostgreSQL database: the
WebReader takes an injected connection factory and the service layer is
replaced at the boundaries being exercised.
"""

from __future__ import annotations

import http.client
import json
import threading
from contextlib import contextmanager
from pathlib import Path

import multae

from category_app import web_reader


class _FakeConnection:
    def __enter__(self):
        return object()

    def __exit__(self, *_args):
        return False


def _connect():
    return _FakeConnection()


def _file_row(file_id: int = 1, **updates):
    row = {
        "file_id": file_id,
        "original_name": None,
        "rel_path": "notes/a.md",
        "mime": "text/markdown",
        "root_key": "/private/root",
        "sha256": "private-hash",
    }
    row.update(updates)
    return row


@contextmanager
def _serve(reader: web_reader.WebReader):
    server = web_reader.create_server("127.0.0.1", 0, reader=reader)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.01},
        daemon=True,
    )
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(port: int, method: str, path: str, body: bytes | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, body=body)
        response = connection.getresponse()
        payload = response.read()
        headers = {key.lower(): value for key, value in response.getheaders()}
        return response.status, headers, payload
    finally:
        connection.close()


def _json(payload: bytes):
    return json.loads(payload.decode("utf-8"))


def test_public_file_hides_internal_fields_and_detects_preview():
    data = web_reader._public_file(
        _file_row(rel_path="notes/demo.multae", mime=None, original_name="Demo")
    )

    assert data == {
        "file_id": 1,
        "title": "Demo",
        "path": "notes/demo.multae",
        "mime": "application/octet-stream",
        "preview": "document",
    }
    assert "root_key" not in data
    assert "sha256" not in data

    assert web_reader._preview_kind(_file_row(rel_path="a.pdf", mime="application/pdf")) == "pdf"
    assert web_reader._preview_kind(_file_row(rel_path="a.png", mime="image/png")) == "image"
    assert web_reader._preview_kind(_file_row(rel_path="a.md", mime="text/markdown")) == "document"
    assert web_reader._preview_kind(_file_row(rel_path="a.bin", mime="application/octet-stream")) == "file"


def test_public_tag_detail_keeps_relation_flag():
    row = {
        "tag_id": 7,
        "tag_name": "relation",
        "tag_info": "",
        "is_relation": True,
        "transitive": False,
        "reflexive": False,
        "is_symmetric": False,
    }

    assert web_reader._public_tag_detail(row)["is_relation"] is True


def test_file_detail_uses_service_page_and_drops_internal_paths(monkeypatch):
    page = {
        "file": _file_row(
            rel_path="notes/a.md",
            root_key="/private/root",
            sha256="private-hash",
        ),
        "tags": [
            {
                "tag_id": 5,
                "tag_name": "math",
                "tag_info": "notes",
                "is_relation": False,
            }
        ],
        "edges_out": [
            {
                "rel": 4,
                "rel_name": "uses",
                "other_id": 2,
                "other_name": "other",
                "other_path": "/private/root/other.md",
                "other_root": "/private/root",
            }
        ],
        "edges_in": [],
    }
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, _fid: page)

    reader = web_reader.WebReader(connect=_connect)
    data = reader.file_detail(1)

    assert data["file"]["mime"] == "text/markdown"
    assert "root_key" not in data["file"]
    assert "sha256" not in data["file"]
    assert data["tags"][0]["tag_name"] == "math"
    assert data["edges_out"] == [
        {"relation_id": 4, "relation": "uses", "file_id": 2, "title": "other"}
    ]


def test_tag_detail_and_search_shapes(monkeypatch):
    page = {
        "tag": {
            "tag_id": 7,
            "tag_name": "relation",
            "tag_info": "",
            "is_relation": True,
            "transitive": True,
            "reflexive": False,
            "is_symmetric": False,
        },
        "files": [_file_row(file_id=2)],
        "edges_out": [
            {
                "rel": 4,
                "rel_name": "uses",
                "other_id": 2,
                "other_name": "other",
            }
        ],
        "edges_in": [],
        "rel_tag_edges": [
            {"src_id": 1, "src_name": "one", "dst_id": 2, "dst_name": "two"}
        ],
        "rel_file_edges": [
            {"src_id": 11, "src_name": "a", "dst_id": 12, "dst_name": "b"}
        ],
    }
    monkeypatch.setattr(web_reader.service, "tag_page", lambda _conn, _tid: page)

    seen: dict[str, object] = {}

    def fake_search(_conn, query: str, *, limit: int = 200):
        seen.update(query=query, limit=limit)
        return {
            "files": [_file_row(file_id=2)],
            "tags": [
                {
                    "tag_id": 7,
                    "tag_name": "relation",
                    "tag_info": "",
                    "is_relation": True,
                }
            ],
        }

    monkeypatch.setattr(web_reader.service, "basic_search", fake_search)
    reader = web_reader.WebReader(connect=_connect)

    tag = reader.tag_detail(7)
    assert tag["tag"]["is_relation"] is True
    assert tag["tag"]["transitive"] is True
    assert tag["rel_tag_edges"][0]["src_name"] == "one"
    assert tag["rel_file_edges"][0]["dst_name"] == "b"

    result = reader.search("  math ", limit=33)
    assert seen == {"query": "math", "limit": 33}
    assert result["files"][0]["file_id"] == 2
    assert result["tags"][0]["tag_name"] == "relation"
    assert reader.search("  ") == {"query": "", "files": [], "tags": []}


def test_markdown_content_resolves_file_cards_and_injects_bridge(tmp_path, monkeypatch):
    root = tmp_path / "root"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "a.md").write_text(
        "# Title\n\n**bold**\n\nSee {{file:2}}",
        encoding="utf-8",
    )
    (root / "b.md").write_text("other", encoding="utf-8")

    def fake_file_page(_conn, file_id: int):
        if file_id != 1:
            return None
        return {
            "file": _file_row(root_key=str(root), rel_path="notes/a.md"),
            "tags": [],
            "edges_out": [],
            "edges_in": [],
        }

    monkeypatch.setattr(web_reader.service, "file_page", fake_file_page)
    monkeypatch.setattr(
        web_reader.db,
        "rows",
        lambda _conn, _sql, _params: [
            {
                "file_id": 2,
                "root_key": str(root),
                "rel_path": "b.md",
                "original_name": "B",
                "mime": "text/markdown",
            }
        ],
    )

    reader = web_reader.WebReader(connect=_connect)
    document = reader.content(1)

    assert "<h1>Title</h1>" in document
    assert 'class="category-file-card" data-file-id="2"' in document
    assert "{{file:2}}" not in document
    assert 'window.webkit.messageHandlers.openFile' in document
    assert 'window.parent.postMessage' in document
    assert "open-link" in document
    assert 'id="reader-content-style"' in document
    assert "article { max-width: 900px; }" in document


def test_multae_content_and_media_extraction(tmp_path, monkeypatch):
    path = tmp_path / "note.multae"
    text = "Hello " + multae.token_for_index(0) + " end"
    multae.write_v1_document(
        path,
        text,
        [
            multae.MediaItem(
                data=b"fake-image",
                mime="image/png",
                title="picture",
                role="media",
            )
        ],
        allow_empty=True,
    )
    page = {
        "file": _file_row(
            root_key=str(tmp_path),
            rel_path="note.multae",
            mime=None,
        ),
        "tags": [],
        "edges_out": [],
        "edges_in": [],
    }
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, _fid: page)

    reader = web_reader.WebReader(connect=_connect)
    document = reader.content(1)

    assert "Hello" in document
    assert "/api/files/1/media/2" in document
    assert reader.media(1, 2) == (b"fake-image", "image/png")
    with web_reader._open_multae(path) as opened:
        assert opened.read_packet(2) == b"fake-image"


def test_http_routes_are_read_only_and_return_json_errors(monkeypatch):
    monkeypatch.setattr(
        web_reader.service,
        "library_counts",
        lambda _conn: {"files": 3, "tags": 2, "relations": 1},
    )
    monkeypatch.setattr(web_reader.service, "list_files", lambda _conn: [])
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, _fid: None)
    reader = web_reader.WebReader(connect=_connect)

    with _serve(reader) as port:
        status, headers, body = _request(port, "GET", "/api/library")
        assert status == 200
        assert headers["content-type"] == "application/json; charset=utf-8"
        assert _json(body) == {"files": 3, "tags": 2, "relations": 1}

        status, headers, body = _request(port, "HEAD", "/api/library")
        assert status == 200
        assert body == b""
        assert int(headers["content-length"]) > 0

        status, headers, body = _request(port, "GET", "/api/files/99")
        assert status == 404
        assert _json(body) == {"error": "未找到文件"}

        status, headers, body = _request(port, "GET", "/api/does-not-exist")
        assert status == 404
        assert _json(body) == {"error": "接口不存在"}

        status, headers, body = _request(port, "POST", "/api/library", b"")
        assert status == 405
        assert headers["allow"] == "GET, HEAD"
        assert body == b""

        status, headers, body = _request(port, "GET", "/")
        assert status == 200
        assert "Category Reader" in body.decode("utf-8")

        status, headers, body = _request(port, "GET", "/app.js")
        assert status == 200
        assert headers["cache-control"] == "no-cache"
        assert b"Category Reader" in body


def test_http_content_and_raw_download_headers(tmp_path, monkeypatch):
    note = tmp_path / "a.md"
    note.write_text("Read **me**", encoding="utf-8")
    page = {
        "file": _file_row(root_key=str(tmp_path), rel_path="a.md"),
        "tags": [],
        "edges_out": [],
        "edges_in": [],
    }
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, _fid: page)
    reader = web_reader.WebReader(connect=_connect)

    with _serve(reader) as port:
        status, headers, body = _request(port, "GET", "/api/files/1/content")
        assert status == 200
        assert headers["content-type"] == "text/html; charset=utf-8"
        assert headers["x-frame-options"] == "SAMEORIGIN"
        assert "Read <strong" in body.decode("utf-8")
        assert "window.parent.postMessage" in body.decode("utf-8")

        status, headers, body = _request(port, "GET", "/api/files/1/raw")
        assert status == 200
        assert headers["content-disposition"].startswith("inline;")
        assert body == b"Read **me**"

        status, headers, body = _request(port, "GET", "/api/files/1/raw?download=1")
        assert status == 200
        assert headers["content-disposition"].startswith("attachment;")
        assert body == b"Read **me**"


def test_http_media_packet_is_streamed(tmp_path, monkeypatch):
    path = tmp_path / "note.multae"
    multae.write_v1_document(
        path,
        "Hello " + multae.token_for_index(0),
        [
            multae.MediaItem(
                data=b"fake-image",
                mime="image/png",
                title="picture",
                role="media",
            )
        ],
        allow_empty=True,
    )
    page = {
        "file": _file_row(
            root_key=str(tmp_path),
            rel_path="note.multae",
            mime=None,
        ),
        "tags": [],
        "edges_out": [],
        "edges_in": [],
    }
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, _fid: page)
    reader = web_reader.WebReader(connect=_connect)

    with _serve(reader) as port:
        status, headers, body = _request(port, "GET", "/api/files/1/media/2")
        assert status == 200
        assert headers["content-type"] == "image/png"
        assert body == b"fake-image"

        status, _headers, _body = _request(port, "GET", "/api/files/1/media/1")
        assert status == 404


def test_unicode_download_header_and_static_assets():
    disposition = web_reader._content_disposition("attachment", "数学 笔记.md")
    assert disposition.startswith('attachment; filename="')
    assert "filename*=UTF-8''" in disposition

    web_root = Path(web_reader.__file__).with_name("web")
    manifest = json.loads((web_root / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    for icon in manifest["icons"]:
        assert (web_root / icon["src"].lstrip("/")).is_file()
    assert (web_root / "service-worker.js").is_file()
    assert (web_root / "app.js").is_file()
    assert (web_root / "styles.css").is_file()


def test_reader_shell_exposes_reading_progress_folder_and_search_shortcuts():
    web_root = Path(web_reader.__file__).with_name("web")
    index = (web_root / "index.html").read_text(encoding="utf-8")
    app = (web_root / "app.js").read_text(encoding="utf-8")
    styles = (web_root / "styles.css").read_text(encoding="utf-8")
    worker = (web_root / "service-worker.js").read_text(encoding="utf-8")

    assert 'id="reading-progress"' in index
    assert 'aria-keyshortcuts="/"' in index
    assert "<svg" in index
    assert "contentDocument.body.scrollHeight" in app
    assert "folderChips" in app
    assert "updateReadingProgress" in app
    assert ".folder-chip" in styles
    assert ".reader-frame.is-measured" in styles
    assert "category-reader-v3" in worker
