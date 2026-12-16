"""Pure-logic tests for web accounts and read permissions.

The database-facing behavior is also exercised against cat_webtest during
manual integration; these tests replace db.rows/db.one and cover the rules
that decide who can see and download what.
"""

from __future__ import annotations

import pytest

from category_app import accounts


def test_password_hash_round_trip_and_malformed_values():
    stored = accounts.hash_password("correct horse")

    assert stored.startswith("scrypt$16384$8$1$")
    assert accounts.verify_password("correct horse", stored) is True
    assert accounts.verify_password("wrong", stored) is False
    assert accounts.verify_password("correct horse", "plain-text") is False
    assert accounts.verify_password("correct horse", "") is False
    with pytest.raises(ValueError):
        accounts.hash_password("")


def test_password_and_username_validation_messages():
    assert accounts.validate_password("correct horse") == "correct horse"
    with pytest.raises(accounts.ValidationError, match="密码至少需要 8 个字符"):
        accounts.validate_password("short")
    with pytest.raises(accounts.ValidationError, match="密码不能全是空白"):
        accounts.validate_password("        ")
    with pytest.raises(accounts.ValidationError, match="密码必须是文本"):
        accounts.validate_password(None)
    assert accounts._clean_username("  Reader  ") == "reader"
    with pytest.raises(accounts.ValidationError, match="用户名需为 2–48 位"):
        accounts._clean_username("a")
    assert accounts._clean_display_name("", "reader") == "reader"


def test_access_context_owner_shortcut_and_reader_sets():
    owner = accounts.AccessContext(
        viewer=accounts.Viewer(account_id=1, username="owner", is_owner=True),
        is_owner=True,
    )
    assert owner.can_read_file(99) is True
    assert owner.can_download(99) is True
    assert owner.can_read_tag(99) is True

    access = accounts.AccessContext(
        viewer=accounts.Viewer(account_id=2, username="reader"),
        is_owner=False,
        file_ids=frozenset({1}),
        tag_ids=frozenset({4}),
        download_ids=frozenset({1}),
    )
    assert access.can_read_file(1) is True
    assert access.can_read_file(2) is False
    assert access.can_download(1) is True
    assert access.can_download(2) is False
    assert access.can_read_tag(4) is True
    assert access.can_read_tag(5) is False


def test_load_access_public_group_and_download_rules(monkeypatch):
    viewer = accounts.Viewer(
        account_id=2,
        username="reader",
        group_ids=frozenset({3}),
    )
    file_rows = [
        {
            "file_id": 1,
            "read_scope": "public",
            "read_group_id": None,
            "download_scope": "owner",
            "download_group_id": None,
        },
        {
            "file_id": 2,
            "read_scope": "group",
            "read_group_id": 3,
            "download_scope": "group",
            "download_group_id": 3,
        },
        {
            "file_id": 3,
            "read_scope": "group",
            "read_group_id": 3,
            "download_scope": "public",
            "download_group_id": None,
        },
        {
            "file_id": 4,
            "read_scope": "public",
            "read_group_id": None,
            "download_scope": "group",
            "download_group_id": 9,
        },
    ]
    tag_rows = [{"tag_id": 4}, {"tag_id": 5}]
    calls: list[tuple[str, tuple]] = []

    def fake_rows(_conn, sql, params=()):
        calls.append((sql, tuple(params)))
        if "from category.file_acl" in sql:
            return file_rows
        return tag_rows

    monkeypatch.setattr(accounts.db, "rows", fake_rows)

    access = accounts.load_access(object(), viewer)

    assert access.is_owner is False
    assert access.file_ids == frozenset({1, 2, 3, 4})
    assert access.download_ids == frozenset({2, 3})
    assert access.tag_ids == frozenset({4, 5})
    assert len(calls) == 2
    assert all(params == ([3],) for _sql, params in calls)


def test_load_access_for_anonymous_only_queries_public_rows(monkeypatch):
    calls: list[tuple[str, tuple]] = []

    def fake_rows(_conn, sql, params=()):
        calls.append((sql, tuple(params)))
        if "from category.file_acl" in sql:
            return [{"file_id": 1, "read_scope": "public", "download_scope": "owner"}]
        return [{"tag_id": 2}]

    monkeypatch.setattr(accounts.db, "rows", fake_rows)

    access = accounts.load_access(object(), accounts.ANONYMOUS)

    assert access.file_ids == frozenset({1})
    assert access.download_ids == frozenset()
    assert access.tag_ids == frozenset({2})
    assert len(calls) == 2
    assert all("public" in sql for sql, _params in calls)
    assert all("read_scope = 'group'" not in sql for sql, _params in calls)


def test_load_access_owner_skips_acl_queries(monkeypatch):
    owner = accounts.Viewer(account_id=1, username="owner", is_owner=True)

    def fail(*_args, **_kwargs):
        raise AssertionError("owner should not query ACL rows")

    monkeypatch.setattr(accounts.db, "rows", fail)
    access = accounts.load_access(object(), owner)
    assert access.is_owner is True
    assert access.file_ids == frozenset()
    assert access.download_ids == frozenset()


def test_authenticate_normalizes_username_and_checks_password(monkeypatch):
    stored = accounts.hash_password("reader-password")
    row = {
        "account_id": 2,
        "username": "reader",
        "display_name": "Reader",
        "password_hash": stored,
        "is_owner": False,
    }
    seen: list[tuple] = []

    def fake_one(_conn, _sql, params=()):
        seen.append(tuple(params))
        return row if params == ("reader",) else None

    monkeypatch.setattr(accounts.db, "one", fake_one)

    assert accounts.authenticate(object(), "  Reader ", "reader-password") == {
        "account_id": 2,
        "username": "reader",
        "display_name": "Reader",
        "is_owner": False,
    }
    assert accounts.authenticate(object(), "reader", "wrong") is None
    assert accounts.authenticate(object(), "", "reader-password") is None
    assert seen == [("reader",), ("reader",)]


def test_validate_scope_requires_known_group(monkeypatch):
    monkeypatch.setattr(accounts.db, "one", lambda *_args, **_kwargs: {"1": 1})
    assert accounts._validate_scope(object(), "group", 7, "读取范围") == ("group", 7)
    assert accounts._validate_scope(object(), "public", None, "读取范围") == (
        "public",
        None,
    )
    with pytest.raises(accounts.ValidationError, match="读取范围必须是 owner、group 或 public"):
        accounts._validate_scope(object(), "friends", None, "读取范围")

    monkeypatch.setattr(accounts.db, "one", lambda *_args, **_kwargs: None)
    with pytest.raises(accounts.ValidationError, match="下载范围指定的组不存在"):
        accounts._validate_scope(object(), "group", 7, "下载范围")


def test_set_file_acl_rejects_download_wider_than_read(monkeypatch):
    monkeypatch.setattr(accounts, "_file_exists", lambda _conn, _file_id: True)
    with pytest.raises(accounts.ValidationError, match="下载范围不能比读取范围更宽"):
        accounts.set_file_acl(
            object(),
            1,
            read_scope="owner",
            download_scope="public",
        )


def test_set_file_acl_requires_same_group_for_read_and_download(monkeypatch):
    monkeypatch.setattr(accounts, "_file_exists", lambda _conn, _file_id: True)
    monkeypatch.setattr(
        accounts,
        "_validate_scope",
        lambda _conn, scope, group_id, label: (scope, group_id),
    )
    with pytest.raises(accounts.ValidationError, match="读取组和下载组必须是同一个组"):
        accounts.set_file_acl(
            object(),
            1,
            read_scope="group",
            read_group_id=7,
            download_scope="group",
            download_group_id=8,
        )


def test_set_file_acl_resets_and_upserts_rows(monkeypatch):
    deleted: list[int] = []
    upserted: list[dict] = []
    monkeypatch.setattr(accounts, "_file_exists", lambda _conn, _file_id: True)
    monkeypatch.setattr(
        accounts,
        "_validate_scope",
        lambda _conn, scope, group_id, label: (scope, group_id),
    )
    monkeypatch.setattr(
        accounts,
        "get_file_acl",
        lambda _conn, file_id: {
            "file_id": file_id,
            "read_scope": "owner",
            "download_scope": "owner",
        },
    )
    monkeypatch.setattr(
        accounts.actions,
        "delete_file_acl",
        lambda _conn, file_id: deleted.append(file_id),
    )

    def record_upsert(_conn, **values):
        upserted.append(values)

    monkeypatch.setattr(accounts.actions, "upsert_file_acl", record_upsert)

    accounts.set_file_acl(
        object(),
        1,
        read_scope="owner",
        download_scope="owner",
    )
    assert deleted == [1]

    accounts.set_file_acl(
        object(),
        1,
        read_scope="public",
        download_scope="owner",
    )
    assert upserted[-1]["file_id"] == 1
    assert upserted[-1]["read_scope"] == "public"
    assert upserted[-1]["download_scope"] == "owner"


def test_create_owner_and_group_rules(monkeypatch):
    monkeypatch.setattr(accounts, "get_owner", lambda _conn: {"account_id": 1})
    with pytest.raises(accounts.ConflictError, match="已存在所有者账户"):
        accounts.create_owner(object(), "owner", "12345678")

    monkeypatch.setattr(
        accounts.db,
        "one",
        lambda _conn, _sql, _params=(): {"is_owner": False},
    )
    with pytest.raises(accounts.ValidationError, match="组所有者必须是库所有者"):
        accounts.create_group(object(), "friends", 2)


def test_group_member_cannot_remove_creator(monkeypatch):
    def fake_one(_conn, sql, _params=()):
        if "from category.library_group" in sql:
            return {"group_id": 3, "owner_account_id": 7}
        return {"1": 1}

    monkeypatch.setattr(accounts.db, "one", fake_one)
    with pytest.raises(accounts.ValidationError, match="不能移除组的创建者"):
        accounts.set_group_member(object(), 3, 7, False)


def test_tag_acl_round_trip_and_owner_reset(monkeypatch):
    deleted: list[int] = []
    upserted: list[dict] = []
    monkeypatch.setattr(accounts, "_tag_exists", lambda _conn, _tag_id: True)
    monkeypatch.setattr(
        accounts,
        "_validate_scope",
        lambda _conn, scope, group_id, label: (scope, group_id),
    )
    monkeypatch.setattr(
        accounts,
        "get_tag_acl",
        lambda _conn, tag_id: {"tag_id": tag_id, "read_scope": "owner", "read_group_id": None},
    )
    monkeypatch.setattr(
        accounts.actions,
        "delete_tag_acl",
        lambda _conn, tag_id: deleted.append(tag_id),
    )

    def record_upsert(_conn, **values):
        upserted.append(values)

    monkeypatch.setattr(accounts.actions, "upsert_tag_acl", record_upsert)

    accounts.set_tag_acl(object(), 4, read_scope="owner")
    assert deleted == [4]

    accounts.set_tag_acl(object(), 4, read_scope="public")
    assert upserted[-1]["tag_id"] == 4
    assert upserted[-1]["read_scope"] == "public"
    assert upserted[-1]["read_group_id"] is None
