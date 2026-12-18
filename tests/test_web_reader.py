"""Tests for the web/PWA reader.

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
import pytest

from category_app import accounts, operations, text_edit, theme, web_reader

OWNER = accounts.Viewer(
    account_id=1,
    username="owner",
    display_name="Owner",
    is_owner=True,
)
READER = accounts.Viewer(
    account_id=2,
    username="reader",
    display_name="Reader",
    group_ids=frozenset({3}),
)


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


def _request(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        payload = response.read()
        headers_out = {key.lower(): value for key, value in response.getheaders()}
        return response.status, headers_out, payload
    finally:
        connection.close()


def _json(payload: bytes):
    return json.loads(payload.decode("utf-8"))


def _owner_cookie() -> dict[str, str]:
    return {"Cookie": "category_session=owner-token"}


def _use_sessions(monkeypatch, reader: web_reader.WebReader, sessions):
    monkeypatch.setattr(
        reader,
        "session_viewer",
        lambda token: sessions.get(token, accounts.ANONYMOUS),
    )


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
    monkeypatch.setattr(
        web_reader.accounts,
        "get_file_acl",
        lambda _conn, _fid: {
            "read_scope": "owner",
            "read_group_id": None,
            "read_group_name": None,
            "download_scope": "owner",
            "download_group_id": None,
            "download_group_name": None,
        },
    )

    reader = web_reader.WebReader(connect=_connect)
    data = reader.file_detail(1, OWNER)

    assert data["file"]["mime"] == "text/markdown"
    assert "root_key" not in data["file"]
    assert "sha256" not in data["file"]
    assert data["tags"][0]["tag_name"] == "math"
    assert data["edges_out"] == [
        {"relation_id": 4, "relation": "uses", "file_id": 2, "title": "other"}
    ]
    assert data["can_download"] is True
    assert data["can_edit"] is True
    assert data["permissions"]["read_scope"] == "owner"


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
    monkeypatch.setattr(
        web_reader.accounts,
        "get_tag_acl",
        lambda _conn, _tid: {
            "read_scope": "owner",
            "read_group_id": None,
            "read_group_name": None,
        },
    )

    seen: dict[str, object] = {}

    def fake_search(
        _conn,
        query: str,
        *,
        limit: int = 200,
        file_ids=None,
        tag_ids=None,
    ):
        seen.update(query=query, limit=limit, file_ids=file_ids, tag_ids=tag_ids)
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

    tag = reader.tag_detail(7, OWNER)
    assert tag["tag"]["is_relation"] is True
    assert tag["tag"]["transitive"] is True
    assert tag["rel_tag_edges"][0]["src_name"] == "one"
    assert tag["rel_file_edges"][0]["dst_name"] == "b"
    assert tag["permissions"]["read_scope"] == "owner"

    result = reader.search("  math ", limit=33, viewer=OWNER)
    assert seen == {
        "query": "math",
        "limit": 33,
        "file_ids": None,
        "tag_ids": None,
    }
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
    document = reader.content(1, OWNER)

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
    document = reader.content(1, OWNER)

    assert "Hello" in document
    assert "/api/files/1/media/2" in document
    assert reader.media(1, 2, OWNER) == (b"fake-image", "image/png")
    with web_reader._open_multae(path) as opened:
        assert opened.read_packet(2) == b"fake-image"


def test_http_routes_return_json_errors_and_static_assets(monkeypatch):
    monkeypatch.setattr(
        web_reader.service,
        "library_counts",
        lambda _conn: {"files": 3, "tags": 2, "relations": 1},
    )
    monkeypatch.setattr(web_reader.service, "list_files", lambda _conn: [])
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, _fid: None)
    reader = web_reader.WebReader(connect=_connect)
    _use_sessions(monkeypatch, reader, {"owner-token": OWNER})

    with _serve(reader) as port:
        status, headers, body = _request(port, "GET", "/api/library", headers=_owner_cookie())
        assert status == 200
        assert headers["content-type"] == "application/json; charset=utf-8"
        assert _json(body) == {"files": 3, "tags": 2, "relations": 1}

        status, headers, body = _request(port, "HEAD", "/api/library", headers=_owner_cookie())
        assert status == 200
        assert body == b""
        assert int(headers["content-length"]) > 0

        status, headers, body = _request(port, "GET", "/api/files/99", headers=_owner_cookie())
        assert status == 404
        assert _json(body) == {"error": "未找到文件"}

        status, headers, body = _request(port, "GET", "/api/does-not-exist", headers=_owner_cookie())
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
    _use_sessions(monkeypatch, reader, {"owner-token": OWNER})

    with _serve(reader) as port:
        status, headers, body = _request(
            port, "GET", "/api/files/1/content", headers=_owner_cookie()
        )
        assert status == 200
        assert headers["content-type"] == "text/html; charset=utf-8"
        assert headers["x-frame-options"] == "SAMEORIGIN"
        assert "Read <strong" in body.decode("utf-8")
        assert "window.parent.postMessage" in body.decode("utf-8")

        status, headers, body = _request(
            port, "GET", "/api/files/1/raw", headers=_owner_cookie()
        )
        assert status == 200
        assert headers["content-type"] == "text/markdown; charset=utf-8"
        assert headers["content-disposition"].startswith("inline;")
        assert body == b"Read **me**"

        status, headers, body = _request(
            port, "GET", "/api/files/1/raw?download=1", headers=_owner_cookie()
        )
        assert status == 200
        assert headers["content-type"] == "text/markdown; charset=utf-8"
        assert headers["content-disposition"].startswith("attachment;")
        assert body == b"Read **me**"


def test_text_content_type_declares_utf8_only_for_text():
    assert web_reader._text_content_type("text/plain") == "text/plain; charset=utf-8"
    assert web_reader._text_content_type("application/json") == (
        "application/json; charset=utf-8"
    )
    assert web_reader._text_content_type("application/pdf") == "application/pdf"
    assert web_reader._text_content_type("image/png") == "image/png"
    assert (
        web_reader._text_content_type("text/plain; charset=iso-8859-1")
        == "text/plain; charset=iso-8859-1"
    )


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
    _use_sessions(monkeypatch, reader, {"owner-token": OWNER})

    with _serve(reader) as port:
        status, headers, body = _request(
            port, "GET", "/api/files/1/media/2", headers=_owner_cookie()
        )
        assert status == 200
        assert headers["content-type"] == "image/png"
        assert body == b"fake-image"

        status, _headers, _body = _request(
            port, "GET", "/api/files/1/media/1", headers=_owner_cookie()
        )
        assert status == 404


def test_http_auth_setup_login_logout_and_session_cookie(monkeypatch):
    reader = web_reader.WebReader(connect=_connect)
    _use_sessions(
        monkeypatch,
        reader,
        {"owner-token": OWNER, "login-token": OWNER, "setup-token": OWNER},
    )
    calls: list[tuple] = []

    def fake_auth_status(viewer):
        return {
            "setup_required": False,
            "authenticated": viewer.authenticated,
            "viewer": (
                {
                    "account_id": viewer.account_id,
                    "username": viewer.username,
                    "display_name": viewer.display_name,
                    "is_owner": viewer.is_owner,
                }
                if viewer.authenticated
                else None
            ),
        }

    def fake_login(username, password):
        calls.append(("login", username, password))
        if (username, password) == ("reader", "correct"):
            return "login-token", OWNER
        return None

    def fake_setup(username, password, display_name):
        calls.append(("setup", username, password, display_name))
        return "setup-token", OWNER

    def fake_logout(token):
        calls.append(("logout", token))

    monkeypatch.setattr(reader, "auth_status", fake_auth_status)
    monkeypatch.setattr(reader, "login", fake_login)
    monkeypatch.setattr(reader, "setup_owner", fake_setup)
    monkeypatch.setattr(reader, "logout", fake_logout)

    with _serve(reader) as port:
        status, headers, body = _request(port, "GET", "/api/auth/status")
        assert status == 200
        assert headers["cache-control"] == "no-store"
        assert _json(body) == {
            "setup_required": False,
            "authenticated": False,
            "viewer": None,
        }

        status, _headers, body = _request(
            port, "GET", "/api/auth/status", headers=_owner_cookie()
        )
        assert status == 200
        assert _json(body)["authenticated"] is True
        assert _json(body)["viewer"]["is_owner"] is True

        wrong = json.dumps({"username": "reader", "password": "wrong"}).encode()
        status, headers, body = _request(
            port,
            "POST",
            "/api/auth/login",
            wrong,
            headers={"Content-Type": "application/json"},
        )
        assert status == 401
        assert _json(body) == {"error": "用户名或密码不正确"}
        assert "set-cookie" not in headers

        good = json.dumps({"username": "reader", "password": "correct"}).encode()
        status, headers, body = _request(
            port,
            "POST",
            "/api/auth/login",
            good,
            headers={"Content-Type": "application/json"},
        )
        assert status == 200
        assert _json(body)["viewer"]["username"] == "owner"
        cookie = headers["set-cookie"]
        assert "category_session=login-token" in cookie
        assert "Path=/" in cookie
        assert "HttpOnly" in cookie
        assert "SameSite=Lax" in cookie
        assert f"Max-Age={accounts.SESSION_TTL_SECONDS}" in cookie

        setup = json.dumps(
            {"username": "owner", "password": "12345678", "display_name": "Owner"}
        ).encode()
        status, headers, body = _request(
            port,
            "POST",
            "/api/auth/setup",
            setup,
            headers={"Content-Type": "application/json"},
        )
        assert status == 200
        assert _json(body)["viewer"]["is_owner"] is True
        assert "category_session=setup-token" in headers["set-cookie"]

        status, headers, body = _request(
            port,
            "POST",
            "/api/auth/logout",
            headers={"Cookie": "category_session=login-token"},
        )
        assert status == 200
        assert _json(body) == {"ok": True}
        assert "Max-Age=0" in headers["set-cookie"]
        assert ("logout", "login-token") in calls


def test_http_setup_is_limited_to_loopback_by_default(monkeypatch):
    reader = web_reader.WebReader(connect=_connect)
    monkeypatch.setattr(web_reader.ReaderRequestHandler, "_setup_allowed", lambda self: False)
    with _serve(reader) as port:
        status, headers, body = _request(
            port,
            "POST",
            "/api/auth/setup",
            b'{"username":"owner","password":"12345678"}',
            headers={"Content-Type": "application/json"},
        )
        assert status == 403
        assert _json(body) == {"error": "首次初始化只能从本机完成"}


def test_http_admin_endpoints_are_owner_only(monkeypatch):
    reader = web_reader.WebReader(connect=_connect)
    _use_sessions(
        monkeypatch,
        reader,
        {"reader-token": READER, "owner-token": OWNER},
    )
    with _serve(reader) as port:
        status, _headers, body = _request(
            port,
            "GET",
            "/api/admin",
            headers={"Cookie": "category_session=reader-token"},
        )
        assert status == 403
        assert _json(body) == {"error": "只有库所有者可以执行此操作"}

        status, _headers, body = _request(
            port,
            "POST",
            "/api/admin/accounts",
            b'{"username":"other","password":"12345678"}',
            headers={
                "Cookie": "category_session=reader-token",
                "Content-Type": "application/json",
            },
        )
        assert status == 403
        assert _json(body) == {"error": "只有库所有者可以执行此操作"}

        monkeypatch.setattr(
            reader,
            "admin_overview",
            lambda viewer: {
                "accounts": [],
                "groups": [],
                "files": [],
                "tags": [],
            },
        )
        status, _headers, body = _request(
            port, "GET", "/api/admin", headers=_owner_cookie()
        )
        assert status == 200
        assert _json(body) == {"accounts": [], "groups": [], "files": [], "tags": []}


def test_http_download_permission_is_separate_from_read_permission(tmp_path, monkeypatch):
    note = tmp_path / "note.md"
    note.write_text("# note", encoding="utf-8")
    blob = tmp_path / "blob.bin"
    blob.write_bytes(b"\x00\x01")

    pages = {
        1: {
            "file": _file_row(
                file_id=1, root_key=str(tmp_path), rel_path="note.md", mime="text/markdown"
            ),
            "tags": [],
            "edges_out": [],
            "edges_in": [],
        },
        2: {
            "file": _file_row(
                file_id=2,
                root_key=str(tmp_path),
                rel_path="blob.bin",
                mime="application/octet-stream",
            ),
            "tags": [],
            "edges_out": [],
            "edges_in": [],
        },
    }
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, fid: pages.get(fid))
    access = accounts.AccessContext(
        viewer=READER,
        is_owner=False,
        file_ids=frozenset({1, 2}),
        tag_ids=frozenset(),
        download_ids=frozenset(),
    )
    anonymous_access = accounts.AccessContext(
        viewer=accounts.ANONYMOUS, is_owner=False
    )
    reader = web_reader.WebReader(connect=_connect)
    monkeypatch.setattr(
        reader,
        "_access",
        lambda _conn, viewer: access if viewer == READER else anonymous_access,
    )
    _use_sessions(monkeypatch, reader, {"reader-token": READER})

    with _serve(reader) as port:
        status, headers, body = _request(
            port,
            "GET",
            "/api/files/1/content",
            headers={"Cookie": "category_session=reader-token"},
        )
        assert status == 200
        assert "note" in body.decode("utf-8")

        status, headers, body = _request(
            port,
            "GET",
            "/api/files/1/raw",
            headers={"Cookie": "category_session=reader-token"},
        )
        assert status == 200
        assert headers["content-disposition"].startswith("inline;")

        status, headers, body = _request(
            port,
            "GET",
            "/api/files/1/raw?download=1",
            headers={"Cookie": "category_session=reader-token"},
        )
        assert status == 403
        assert _json(body) == {"error": "当前账户没有下载此文件的权限"}

        status, headers, body = _request(
            port,
            "GET",
            "/api/files/2/raw",
            headers={"Cookie": "category_session=reader-token"},
        )
        assert status == 403

        status, headers, body = _request(port, "GET", "/api/files/1/content")
        assert status == 404
        assert _json(body) == {"error": "未找到文件"}


def test_visibility_filters_resources_relations_and_search(monkeypatch):
    access = accounts.AccessContext(
        viewer=READER,
        is_owner=False,
        file_ids=frozenset({1, 2}),
        tag_ids=frozenset({4, 5, 7}),
        download_ids=frozenset({1}),
    )
    reader = web_reader.WebReader(connect=_connect)
    monkeypatch.setattr(reader, "_access", lambda _conn, viewer: access)
    monkeypatch.setattr(
        web_reader.service,
        "list_files",
        lambda _conn: [
            _file_row(file_id=1),
            _file_row(file_id=2),
            _file_row(file_id=3),
        ],
    )
    monkeypatch.setattr(
        web_reader.service,
        "list_tags",
        lambda _conn: [
            {"tag_id": 4, "tag_name": "four", "tag_info": "", "is_relation": False},
            {"tag_id": 5, "tag_name": "five", "tag_info": "", "is_relation": False},
            {"tag_id": 6, "tag_name": "six", "tag_info": "", "is_relation": False},
        ],
    )

    def fake_file_page(_conn, file_id):
        if file_id not in {1, 2, 3}:
            return None
        return {
            "file": _file_row(file_id=file_id),
            "tags": [
                {"tag_id": 4, "tag_name": "four", "tag_info": "", "is_relation": False},
                {"tag_id": 6, "tag_name": "six", "tag_info": "", "is_relation": False},
            ],
            "edges_out": [
                {"rel": 7, "rel_name": "uses", "other_id": 2, "other_name": "two"},
                {"rel": 7, "rel_name": "uses", "other_id": 3, "other_name": "three"},
                {"rel": 8, "rel_name": "secret", "other_id": 2, "other_name": "two"},
            ],
            "edges_in": [],
        }

    def fake_tag_page(_conn, tag_id):
        if tag_id != 5:
            return None
        return {
            "tag": {
                "tag_id": 5,
                "tag_name": "five",
                "tag_info": "",
                "is_relation": False,
                "transitive": False,
                "reflexive": False,
                "is_symmetric": False,
            },
            "files": [_file_row(file_id=1), _file_row(file_id=2), _file_row(file_id=3)],
            "edges_out": [
                {"rel": 7, "rel_name": "uses", "other_id": 4, "other_name": "four"},
                {"rel": 7, "rel_name": "uses", "other_id": 6, "other_name": "six"},
                {"rel": 8, "rel_name": "secret", "other_id": 4, "other_name": "four"},
            ],
            "edges_in": [],
            "rel_tag_edges": [
                {"src_id": 4, "src_name": "four", "dst_id": 5, "dst_name": "five"},
                {"src_id": 4, "src_name": "four", "dst_id": 6, "dst_name": "six"},
            ],
            "rel_file_edges": [
                {"src_id": 1, "src_name": "one", "dst_id": 2, "dst_name": "two"},
                {"src_id": 1, "src_name": "one", "dst_id": 3, "dst_name": "three"},
            ],
        }

    monkeypatch.setattr(web_reader.service, "file_page", fake_file_page)
    monkeypatch.setattr(web_reader.service, "tag_page", fake_tag_page)

    assert [row["file_id"] for row in reader.files(READER)] == [1, 2]
    assert [row["tag_id"] for row in reader.tags(READER)] == [4, 5]

    detail = reader.file_detail(1, READER)
    assert [tag["tag_id"] for tag in detail["tags"]] == [4]
    assert [edge["file_id"] for edge in detail["edges_out"]] == [2]
    assert detail["edges_out"][0]["relation_id"] == 7
    assert detail["can_download"] is True
    with pytest.raises(web_reader.NotFoundError):
        reader.file_detail(3, READER)

    tag = reader.tag_detail(5, READER)
    assert [row["file_id"] for row in tag["files"]] == [1, 2]
    assert [row["tag_id"] for row in tag["edges_out"]] == [4]
    assert [row["dst_id"] for row in tag["rel_tag_edges"]] == [5]
    assert [row["dst_id"] for row in tag["rel_file_edges"]] == [2]
    with pytest.raises(web_reader.NotFoundError):
        reader.tag_detail(6, READER)

    seen: dict[str, object] = {}

    def fake_search(_conn, query, *, limit=200, file_ids=None, tag_ids=None):
        seen.update(limit=limit, file_ids=file_ids, tag_ids=tag_ids)
        return {"files": [], "tags": []}

    monkeypatch.setattr(web_reader.service, "basic_search", fake_search)
    reader.search("needle", limit=7, viewer=READER)
    assert seen["limit"] == 7
    assert set(seen["file_ids"]) == {1, 2}
    assert set(seen["tag_ids"]) == {4, 5, 7}


def test_file_refs_skip_hidden_file_cards(tmp_path, monkeypatch):
    target = tmp_path / "b.md"
    target.write_text("b", encoding="utf-8")
    access = accounts.AccessContext(
        viewer=READER,
        is_owner=False,
        file_ids=frozenset({1, 2}),
        tag_ids=frozenset(),
        download_ids=frozenset(),
    )
    seen: list[list[int]] = []

    def fake_rows(_conn, _sql, params):
        seen.append(list(params[0]))
        return [
            {
                "file_id": 2,
                "root_key": str(tmp_path),
                "rel_path": "b.md",
                "original_name": "B",
                "mime": "text/markdown",
            }
        ]

    monkeypatch.setattr(web_reader.db, "rows", fake_rows)
    reader = web_reader.WebReader(connect=_connect)
    refs = reader._file_refs(object(), "{{file:2}} {{file:3}}", 1, access)
    assert seen == [[2]]
    assert set(refs) == {2}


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
    assert "category-reader-v6" in worker


def test_reader_shell_exposes_owner_editor_controls():
    web_root = Path(web_reader.__file__).with_name("web")
    app = (web_root / "app.js").read_text(encoding="utf-8")
    styles = (web_root / "styles.css").read_text(encoding="utf-8")
    manifest = json.loads((web_root / "manifest.webmanifest").read_text(encoding="utf-8"))

    assert "renderFileEdit" in app
    assert 'id="file-edit-form"' in app
    assert "data-editor-save" in app
    assert "can_edit" in app
    assert "beforeunload" in app
    assert "未保存的修改" in app
    assert ".editor-textarea" in styles
    assert "只读" not in manifest["description"]


def test_edit_methods_require_owner(monkeypatch):
    reader = web_reader.WebReader(connect=_connect)

    with pytest.raises(accounts.AuthenticationError) as anonymous:
        reader.edit_source(1)
    assert anonymous.value.status == 401

    with pytest.raises(accounts.AccessDeniedError) as reader_error:
        reader.edit_source(1, READER)
    assert reader_error.value.status == 403

    with pytest.raises(accounts.AccessDeniedError):
        reader.save_source(1, "new\n", "a" * 64, READER)


@pytest.mark.parametrize(
    ("operation_name", "error", "status"),
    [
        ("read_text_edit", FileNotFoundError("未找到文件"), 404),
        ("read_text_edit", text_edit.NotEditableError("此文件不支持在线编辑"), 415),
        (
            "read_text_edit",
            text_edit.TextFileTooLargeError("文件超过 8 MB，暂不支持在线编辑"),
            413,
        ),
        ("read_text_edit", text_edit.TextEncodingError("文件不是 UTF-8 文本"), 422),
        ("read_text_edit", text_edit.TextReadError("读取文件失败"), 422),
        ("save_text_edit", text_edit.TextValidationError("content 必须是字符串"), 400),
        ("save_text_edit", text_edit.TextConflictError("文件已被修改"), 409),
        ("save_text_edit", text_edit.SelfReferenceError([1]), 400),
        ("save_text_edit", text_edit.TextWriteError("保存文件失败"), 500),
    ],
)
def test_edit_methods_map_errors_to_http_statuses(
    monkeypatch, operation_name, error, status
):
    def raise_error(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(web_reader.operations, operation_name, raise_error)
    reader = web_reader.WebReader(connect=_connect)

    with pytest.raises(web_reader.ReaderError) as caught:
        if operation_name == "read_text_edit":
            reader.edit_source(1, OWNER)
        else:
            reader.save_source(1, "new\n", "a" * 64, OWNER)

    assert caught.value.status == status
    assert caught.value.message == str(error)


def test_file_detail_marks_can_edit_false_for_reader(monkeypatch):
    page = {
        "file": _file_row(),
        "tags": [],
        "edges_out": [],
        "edges_in": [],
    }
    access = accounts.AccessContext(
        viewer=READER,
        is_owner=False,
        file_ids=frozenset({1}),
        tag_ids=frozenset(),
        download_ids=frozenset(),
    )
    monkeypatch.setattr(web_reader.service, "file_page", lambda _conn, _fid: page)
    reader = web_reader.WebReader(connect=_connect)
    monkeypatch.setattr(reader, "_access", lambda _conn, viewer: access)

    assert reader.file_detail(1, READER)["can_edit"] is False


def test_http_edit_requires_owner_and_saves_text_with_history(tmp_path, monkeypatch):
    note = tmp_path / "note.md"
    note.write_bytes(b"old\n")
    page = {
        "file": _file_row(
            file_id=1,
            root_key=str(tmp_path),
            rel_path="note.md",
            mime="text/markdown",
        ),
        "tags": [],
        "edges_out": [],
        "edges_in": [],
    }
    monkeypatch.setattr(operations.db, "connect", _connect)
    monkeypatch.setattr(operations.service, "file_page", lambda _conn, _fid: page)
    monkeypatch.setattr(operations, "_history_limits", lambda: (5, 7))
    monkeypatch.setenv("CATEGORY_HISTORY_DIR", str(tmp_path / "history"))
    reader = web_reader.WebReader(connect=_connect)
    _use_sessions(
        monkeypatch,
        reader,
        {"owner-token": OWNER, "reader-token": READER},
    )

    with _serve(reader) as port:
        status, _headers, body = _request(port, "GET", "/api/files/1/edit")
        assert status == 401
        assert _json(body) == {"error": "请先登录"}

        status, _headers, body = _request(
            port,
            "GET",
            "/api/files/1/edit",
            headers={"Cookie": "category_session=reader-token"},
        )
        assert status == 403
        assert _json(body) == {"error": "只有库所有者可以执行此操作"}

        status, headers, body = _request(
            port, "GET", "/api/files/1/edit", headers=_owner_cookie()
        )
        assert status == 200
        assert headers["cache-control"] == "no-store"
        source = _json(body)
        assert source["content"] == "old\n"
        assert source["size"] == 4
        assert source["file"]["file_id"] == 1
        assert "root_key" not in source["file"]

        payload = json.dumps(
            {"content": "new\n", "base_sha256": source["sha256"]}
        ).encode()
        status, _headers, body = _request(
            port,
            "POST",
            "/api/files/1/edit",
            payload,
            headers={
                **_owner_cookie(),
                "Content-Type": "application/json",
            },
        )
        assert status == 200
        result = _json(body)
        assert result["changed"] is True
        assert result["snapshot"] is True
        assert result["size"] == 4
        assert result["file"]["file_id"] == 1
        assert note.read_bytes() == b"new\n"

        status, _headers, body = _request(
            port,
            "POST",
            "/api/files/1/edit",
            payload,
            headers={
                **_owner_cookie(),
                "Content-Type": "application/json",
            },
        )
        assert status == 409
        assert _json(body) == {"error": "文件已被修改，请重新加载后再保存"}

        status, _headers, body = _request(
            port,
            "GET",
            "/api/files/1/edit",
            headers={"Cookie": "category_session=reader-token"},
        )
        assert status == 403


def test_http_edit_accepts_a_body_larger_than_the_regular_json_limit(
    monkeypatch,
):
    reader = web_reader.WebReader(connect=_connect)
    _use_sessions(monkeypatch, reader, {"owner-token": OWNER})
    seen: dict[str, object] = {}

    def fake_save(file_id, content, base_sha256, viewer):
        seen.update(
            file_id=file_id,
            content=content,
            base_sha256=base_sha256,
            viewer=viewer,
        )
        return {
            "file": web_reader._public_file(_file_row()),
            "sha256": "f" * 64,
            "size": len(content),
            "changed": True,
            "snapshot": True,
        }

    monkeypatch.setattr(reader, "save_source", fake_save)
    content = "x" * 70_000
    payload = json.dumps(
        {"content": content, "base_sha256": "0" * 64}
    ).encode()
    assert len(payload) > web_reader.MAX_JSON_BYTES

    with _serve(reader) as port:
        status, _headers, body = _request(
            port,
            "POST",
            "/api/files/1/edit",
            payload,
            headers={
                **_owner_cookie(),
                "Content-Type": "application/json",
            },
        )

    assert status == 200
    assert _json(body)["changed"] is True
    assert seen["file_id"] == 1
    assert seen["content"] == content
    assert seen["base_sha256"] == "0" * 64
    assert seen["viewer"] == OWNER



def test_page_theme_stamps_html_and_browser_color() -> None:
    document = (
        '<html lang="zh"><head>'
        '<meta name="theme-color" content="#235e57"></head></html>'
    )
    light = web_reader._apply_page_theme(document, "light")
    dark = web_reader._apply_page_theme(document, "dark")

    assert 'data-theme="light"' in light
    assert f'content="{theme.LIGHT["accent"]}"' in light
    assert 'data-theme="dark"' in dark
    assert f'content="{theme.DARK["paper"]}"' in dark


def test_reader_theme_mode_accepts_a_callable() -> None:
    current = {"mode": "light"}
    reader = web_reader.WebReader(
        connect=_connect, theme_mode=lambda: current["mode"]
    )

    assert reader.theme_mode() == "light"
    current["mode"] = "dark"
    assert reader.theme_mode() == "dark"
