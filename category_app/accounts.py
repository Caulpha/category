"""Accounts, sessions, groups and read permissions for the web reader.

The library has one owner.  The owner can read and write everything.  Other
accounts are readers: resources without an ACL row are private to the owner,
and a file may expose a narrower download permission than its reader
visibility.  Functions that write take an existing connection and do not open
a transaction; the web layer and CLI call them through ``operations``.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import re
import secrets
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from . import actions, db

READ_SCOPES = ("owner", "group", "public")
SCOPE_RANK = {"owner": 0, "group": 1, "public": 2}
SESSION_COOKIE = "category_session"
SESSION_TTL = timedelta(days=30)
SESSION_TTL_SECONDS = int(SESSION_TTL.total_seconds())
USERNAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{1,47}$")
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 256
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_MAXMEM = 64 * 1024 * 1024


class AccountError(Exception):
    """Base class for errors that map directly to an HTTP response."""

    status = 400

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ValidationError(AccountError):
    status = 400


class AuthenticationError(AccountError):
    status = 401


class AccessDeniedError(AccountError):
    status = 403


class ResourceNotFoundError(AccountError):
    status = 404


class ConflictError(AccountError):
    status = 409


def _clean_username(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("用户名必须是文本")
    username = value.strip().lower()
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValidationError("用户名需为 2–48 位字母、数字、下划线、点或连字符")
    return username


def _clean_display_name(value: Any, username: str) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValidationError("显示名称必须是文本")
    display_name = value.strip()
    if len(display_name) > 80:
        raise ValidationError("显示名称不能超过 80 个字符")
    return display_name or username


def validate_password(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("密码必须是文本")
    if len(value) < PASSWORD_MIN_LENGTH:
        raise ValidationError(f"密码至少需要 {PASSWORD_MIN_LENGTH} 个字符")
    if len(value) > PASSWORD_MAX_LENGTH:
        raise ValidationError(f"密码不能超过 {PASSWORD_MAX_LENGTH} 个字符")
    if not value.strip():
        raise ValidationError("密码不能全是空白")
    return value


def _b64encode(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.b64decode(value.encode("ascii"), validate=True)


def hash_password(password: str) -> str:
    """Hash a password using scrypt with a fresh random salt."""

    if not isinstance(password, str) or not password:
        raise ValueError("password must be a non-empty string")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
        maxmem=SCRYPT_MAXMEM,
    )
    return "scrypt${}${}${}${}${}".format(
        SCRYPT_N,
        SCRYPT_R,
        SCRYPT_P,
        _b64encode(salt),
        _b64encode(digest),
    )


def verify_password(password: str, stored: str) -> bool:
    if not isinstance(password, str) or not isinstance(stored, str):
        return False
    try:
        algorithm, raw_n, raw_r, raw_p, raw_salt, raw_digest = stored.split("$")
        if algorithm != "scrypt":
            return False
        n, r, p = int(raw_n), int(raw_r), int(raw_p)
        if n < 2**12 or n > 2**20 or r < 1 or r > 32 or p < 1 or p > 16:
            return False
        salt = _b64decode(raw_salt)
        expected = _b64decode(raw_digest)
        if not salt or len(expected) > 64:
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=SCRYPT_MAXMEM,
        )
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(actual, expected)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Viewer:
    account_id: int | None = None
    username: str = ""
    display_name: str = ""
    is_owner: bool = False
    group_ids: frozenset[int] = frozenset()

    @property
    def authenticated(self) -> bool:
        return self.account_id is not None


ANONYMOUS = Viewer()


@dataclass(frozen=True)
class AccessContext:
    """Readable resource ids for one viewer.

    Owners are handled by the ``is_owner`` shortcut.  For everyone else the
    sets contain ids explicitly exposed to the viewer's account or groups.
    """

    viewer: Viewer
    is_owner: bool
    file_ids: frozenset[int] = frozenset()
    tag_ids: frozenset[int] = frozenset()
    download_ids: frozenset[int] = frozenset()

    def can_read_file(self, file_id: int) -> bool:
        return self.is_owner or int(file_id) in self.file_ids

    def can_download(self, file_id: int) -> bool:
        return self.is_owner or int(file_id) in self.download_ids

    def can_read_tag(self, tag_id: int) -> bool:
        return self.is_owner or int(tag_id) in self.tag_ids


def public_account(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "account_id": int(row["account_id"]),
        "username": str(row["username"]),
        "display_name": str(row.get("display_name") or row["username"]),
        "is_owner": bool(row.get("is_owner", False)),
    }


def viewer_for_account(conn: Any, row: dict[str, Any]) -> Viewer:
    account_id = int(row["account_id"])
    group_rows = db.rows(
        conn,
        "select group_id from category.group_member where account_id = %s",
        (account_id,),
    )
    return Viewer(
        account_id=account_id,
        username=str(row.get("username") or ""),
        display_name=str(row.get("display_name") or row.get("username") or ""),
        is_owner=bool(row.get("is_owner", False)),
        group_ids=frozenset(int(item["group_id"]) for item in group_rows),
    )


def get_owner(conn: Any) -> dict[str, Any] | None:
    return db.one(
        conn,
        """
        select account_id, username, display_name, is_owner
        from category.account
        where is_owner
        limit 1
        """,
    )


def setup_required(conn: Any) -> bool:
    return get_owner(conn) is None


def require_owner(viewer: Viewer) -> None:
    if not viewer.is_owner:
        raise AccessDeniedError("只有库所有者可以执行此操作")


def list_accounts(conn: Any) -> list[dict[str, Any]]:
    rows = db.rows(
        conn,
        """
        select account_id, username, display_name, is_owner
        from category.account
        order by account_id
        """,
    )
    return [public_account(row) for row in rows]


def authenticate(conn: Any, username: str, password: str) -> dict[str, Any] | None:
    if not isinstance(username, str) or not isinstance(password, str):
        return None
    username = username.strip().lower()
    if not username:
        return None
    row = db.one(
        conn,
        """
        select account_id, username, display_name, password_hash, is_owner
        from category.account
        where lower(username) = %s
        """,
        (username,),
    )
    if row is None or not verify_password(password, str(row.get("password_hash") or "")):
        return None
    return public_account(row)


def _account_exists(conn: Any, account_id: int) -> bool:
    return (
        db.one(
            conn,
            "select 1 from category.account where account_id = %s",
            (int(account_id),),
        )
        is not None
    )


def create_owner(
    conn: Any,
    username: Any,
    password: Any,
    display_name: Any = "",
) -> dict[str, Any]:
    username = _clean_username(username)
    display_name = _clean_display_name(display_name, username)
    password = validate_password(password)
    if get_owner(conn) is not None:
        raise ConflictError("已存在所有者账户")
    if db.one(
        conn,
        "select 1 from category.account where lower(username) = %s",
        (username,),
    ) is not None:
        raise ConflictError("用户名已存在")
    password_hash = hash_password(password)
    try:
        row = actions.insert_account_record(
            conn,
            username=username,
            display_name=display_name,
            password_hash=password_hash,
            is_owner=True,
        )
    except Exception as exc:
        _reraise_unique_conflict(exc, "用户名已存在或已存在所有者账户")
    if row is None:
        raise ConflictError("无法创建所有者账户")
    return public_account(row)


def create_account(
    conn: Any,
    username: Any,
    password: Any,
    display_name: Any = "",
) -> dict[str, Any]:
    username = _clean_username(username)
    display_name = _clean_display_name(display_name, username)
    password = validate_password(password)
    if db.one(
        conn,
        "select 1 from category.account where lower(username) = %s",
        (username,),
    ) is not None:
        raise ConflictError("用户名已存在")
    password_hash = hash_password(password)
    try:
        row = actions.insert_account_record(
            conn,
            username=username,
            display_name=display_name,
            password_hash=password_hash,
            is_owner=False,
        )
    except Exception as exc:
        _reraise_unique_conflict(exc, "用户名已存在")
    if row is None:
        raise ConflictError("无法创建账户")
    return public_account(row)


def _reraise_unique_conflict(exc: Exception, message: str) -> None:
    import psycopg

    if isinstance(exc, psycopg.errors.UniqueViolation):
        raise ConflictError(message) from exc
    raise exc


def create_session(conn: Any, account_id: int, *, now: datetime | None = None) -> str:
    if not _account_exists(conn, account_id):
        raise ResourceNotFoundError("未找到账户")
    token = secrets.token_urlsafe(32)
    expires_at = (now or _now()) + SESSION_TTL
    actions.purge_expired_sessions(conn)
    actions.insert_account_session(
        conn,
        _token_hash(token),
        int(account_id),
        expires_at,
    )
    return token


def session_viewer(conn: Any, token: str | None) -> Viewer:
    if not token:
        return ANONYMOUS
    token = str(token).strip()
    if not token:
        return ANONYMOUS
    row = db.one(
        conn,
        """
        select a.account_id, a.username, a.display_name, a.is_owner
        from category.account_session s
        join category.account a on a.account_id = s.account_id
        where s.token_hash = %s and s.expires_at > now()
        """,
        (_token_hash(token),),
    )
    if row is None:
        return ANONYMOUS
    return viewer_for_account(conn, row)


def delete_session(conn: Any, token: str | None) -> None:
    if not token:
        return
    actions.delete_account_session(conn, _token_hash(str(token).strip()))


def _download_allowed(row: dict[str, Any], viewer: Viewer) -> bool:
    scope = str(row.get("download_scope") or "owner")
    if scope == "public":
        return True
    if scope == "group":
        group_id = row.get("download_group_id")
        return group_id is not None and int(group_id) in viewer.group_ids
    return False


def load_access(conn: Any, viewer: Viewer) -> AccessContext:
    if viewer.is_owner:
        return AccessContext(viewer=viewer, is_owner=True)

    group_ids = sorted(viewer.group_ids)
    if group_ids:
        file_rows = db.rows(
            conn,
            """
            select file_id, read_scope, read_group_id,
                   download_scope, download_group_id
            from category.file_acl
            where read_scope = 'public'
               or (read_scope = 'group' and read_group_id = any(%s::bigint[]))
            """,
            (group_ids,),
        )
        tag_rows = db.rows(
            conn,
            """
            select tag_id
            from category.tag_acl
            where read_scope = 'public'
               or (read_scope = 'group' and read_group_id = any(%s::bigint[]))
            """,
            (group_ids,),
        )
    else:
        file_rows = db.rows(
            conn,
            """
            select file_id, read_scope, read_group_id,
                   download_scope, download_group_id
            from category.file_acl
            where read_scope = 'public'
            """,
        )
        tag_rows = db.rows(
            conn,
            """
            select tag_id
            from category.tag_acl
            where read_scope = 'public'
            """,
        )

    return AccessContext(
        viewer=viewer,
        is_owner=False,
        file_ids=frozenset(int(row["file_id"]) for row in file_rows),
        tag_ids=frozenset(int(row["tag_id"]) for row in tag_rows),
        download_ids=frozenset(
            int(row["file_id"]) for row in file_rows if _download_allowed(row, viewer)
        ),
    )


def _clean_group_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValidationError("组名必须是文本")
    name = value.strip()
    if not name:
        raise ValidationError("组名不能为空")
    if len(name) > 80:
        raise ValidationError("组名不能超过 80 个字符")
    return name


def _clean_group_id(value: Any) -> int:
    if isinstance(value, bool):
        raise ValidationError("组编号必须是整数")
    try:
        group_id = int(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("组编号必须是整数") from exc
    if group_id <= 0:
        raise ValidationError("组编号必须是整数")
    return group_id


def _validate_scope(
    conn: Any,
    scope: Any,
    group_id: Any,
    label: str,
) -> tuple[str, int | None]:
    if not isinstance(scope, str) or scope not in READ_SCOPES:
        raise ValidationError(f"{label}必须是 owner、group 或 public")
    if scope != "group":
        return scope, None
    group_id = _clean_group_id(group_id)
    if db.one(
        conn,
        "select 1 from category.library_group where group_id = %s",
        (group_id,),
    ) is None:
        raise ValidationError(f"{label}指定的组不存在")
    return scope, group_id


def get_group(conn: Any, group_id: int) -> dict[str, Any] | None:
    row = db.one(
        conn,
        """
        select g.group_id, g.group_name, g.owner_account_id, g.created_at,
               coalesce(
                   array_agg(m.account_id order by m.account_id)
                       filter (where m.account_id is not null),
                   '{}'
               ) as member_ids
        from category.library_group g
        left join category.group_member m on m.group_id = g.group_id
        where g.group_id = %s
        group by g.group_id
        """,
        (int(group_id),),
    )
    if row is None:
        return None
    return {
        "group_id": int(row["group_id"]),
        "group_name": str(row["group_name"]),
        "owner_account_id": int(row["owner_account_id"]),
        "member_ids": [int(item) for item in (row.get("member_ids") or [])],
    }


def list_groups(conn: Any) -> list[dict[str, Any]]:
    rows = db.rows(
        conn,
        """
        select g.group_id, g.group_name, g.owner_account_id, g.created_at,
               coalesce(
                   array_agg(m.account_id order by m.account_id)
                       filter (where m.account_id is not null),
                   '{}'
               ) as member_ids
        from category.library_group g
        left join category.group_member m on m.group_id = g.group_id
        group by g.group_id
        order by lower(g.group_name), g.group_id
        """,
    )
    return [
        {
            "group_id": int(row["group_id"]),
            "group_name": str(row["group_name"]),
            "owner_account_id": int(row["owner_account_id"]),
            "member_ids": [int(item) for item in (row.get("member_ids") or [])],
        }
        for row in rows
    ]


def _clean_member_ids(values: Iterable[Any]) -> list[int]:
    if values is None:
        return []
    if isinstance(values, (str, bytes)):
        raise ValidationError("成员列表格式不正确")
    try:
        items = list(values)
    except TypeError as exc:
        raise ValidationError("成员列表格式不正确") from exc
    ids: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise ValidationError("成员编号必须是整数")
        try:
            account_id = int(item)
        except (TypeError, ValueError) as exc:
            raise ValidationError("成员编号必须是整数") from exc
        if account_id <= 0:
            raise ValidationError("成员编号必须是整数")
        ids.append(account_id)
    return sorted(set(ids))


def create_group(
    conn: Any,
    group_name: Any,
    owner_account_id: Any,
    member_ids: Iterable[Any] = (),
) -> dict[str, Any]:
    name = _clean_group_name(group_name)
    owner_id = int(owner_account_id)
    owner_row = db.one(
        conn,
        "select is_owner from category.account where account_id = %s",
        (owner_id,),
    )
    if owner_row is None:
        raise ResourceNotFoundError("未找到账户")
    if not bool(owner_row.get("is_owner")):
        raise ValidationError("组所有者必须是库所有者")
    if db.one(
        conn,
        "select 1 from category.library_group where lower(group_name) = %s",
        (name.lower(),),
    ) is not None:
        raise ConflictError("组名已存在")
    ids = _clean_member_ids(member_ids)
    all_ids = sorted(set([owner_id, *ids]))
    found = {
        int(row["account_id"])
        for row in db.rows(
            conn,
            "select account_id from category.account where account_id = any(%s::bigint[])",
            (all_ids,),
        )
    }
    missing = [account_id for account_id in all_ids if account_id not in found]
    if missing:
        raise ValidationError("组成员不存在")
    try:
        row = actions.insert_library_group(conn, name, owner_id)
    except Exception as exc:
        _reraise_unique_conflict(exc, "组名已存在")
    if row is None:
        raise ConflictError("无法创建组")
    group_id = int(row["group_id"])
    for account_id in all_ids:
        actions.add_group_member(conn, group_id, account_id)
    group = get_group(conn, group_id)
    if group is None:
        raise ConflictError("无法读取新创建的组")
    return group


def set_group_member(
    conn: Any,
    group_id: int,
    account_id: Any,
    present: bool,
) -> dict[str, Any]:
    group_id = _clean_group_id(group_id)
    group = db.one(
        conn,
        "select group_id, owner_account_id from category.library_group where group_id = %s",
        (group_id,),
    )
    if group is None:
        raise ResourceNotFoundError("未找到组")
    if isinstance(account_id, bool):
        raise ValidationError("账户编号必须是整数")
    try:
        account_id = int(account_id)
    except (TypeError, ValueError) as exc:
        raise ValidationError("账户编号必须是整数") from exc
    if account_id <= 0:
        raise ValidationError("账户编号必须是整数")
    if not _account_exists(conn, account_id):
        raise ResourceNotFoundError("未找到账户")
    if not present and account_id == int(group["owner_account_id"]):
        raise ValidationError("不能移除组的创建者")
    if present:
        actions.add_group_member(conn, group_id, account_id)
    else:
        actions.remove_group_member(conn, group_id, account_id)
    result = get_group(conn, group_id)
    if result is None:
        raise ResourceNotFoundError("未找到组")
    return result


def _file_exists(conn: Any, file_id: int) -> bool:
    return db.one(
        conn,
        "select 1 from category.file where file_id = %s",
        (int(file_id),),
    ) is not None


def _tag_exists(conn: Any, tag_id: int) -> bool:
    return db.one(
        conn,
        "select 1 from category.tag where tag_id = %s",
        (int(tag_id),),
    ) is not None


def _validate_updated_by(conn: Any, updated_by: Any) -> int | None:
    if updated_by is None:
        return None
    if isinstance(updated_by, bool):
        raise ValidationError("更新者编号必须是整数")
    try:
        account_id = int(updated_by)
    except (TypeError, ValueError) as exc:
        raise ValidationError("更新者编号必须是整数") from exc
    if not _account_exists(conn, account_id):
        raise ValidationError("更新者不存在")
    return account_id


def get_file_acl(conn: Any, file_id: int) -> dict[str, Any]:
    row = db.one(
        conn,
        """
        select read_scope, read_group_id, download_scope, download_group_id
        from category.file_acl
        where file_id = %s
        """,
        (int(file_id),),
    )
    if row is None:
        return {
            "file_id": int(file_id),
            "read_scope": "owner",
            "read_group_id": None,
            "download_scope": "owner",
            "download_group_id": None,
        }
    return {
        "file_id": int(file_id),
        "read_scope": str(row["read_scope"]),
        "read_group_id": (
            int(row["read_group_id"]) if row.get("read_group_id") is not None else None
        ),
        "download_scope": str(row["download_scope"]),
        "download_group_id": (
            int(row["download_group_id"])
            if row.get("download_group_id") is not None
            else None
        ),
    }


def set_file_acl(
    conn: Any,
    file_id: int,
    *,
    read_scope: Any,
    read_group_id: Any = None,
    download_scope: Any,
    download_group_id: Any = None,
    updated_by: Any = None,
) -> dict[str, Any]:
    file_id = int(file_id)
    if not _file_exists(conn, file_id):
        raise ResourceNotFoundError("未找到文件")
    read_scope, read_group_id = _validate_scope(
        conn, read_scope, read_group_id, "读取范围"
    )
    download_scope, download_group_id = _validate_scope(
        conn, download_scope, download_group_id, "下载范围"
    )
    if SCOPE_RANK[download_scope] > SCOPE_RANK[read_scope]:
        raise ValidationError("下载范围不能比读取范围更宽")
    if (
        read_scope == "group"
        and download_scope == "group"
        and read_group_id != download_group_id
    ):
        raise ValidationError("读取组和下载组必须是同一个组")
    updater = _validate_updated_by(conn, updated_by)
    if read_scope == "owner" and download_scope == "owner":
        actions.delete_file_acl(conn, file_id)
    else:
        actions.upsert_file_acl(
            conn,
            file_id=file_id,
            read_scope=read_scope,
            read_group_id=read_group_id,
            download_scope=download_scope,
            download_group_id=download_group_id,
            updated_by=updater,
        )
    return get_file_acl(conn, file_id)


def get_tag_acl(conn: Any, tag_id: int) -> dict[str, Any]:
    row = db.one(
        conn,
        """
        select read_scope, read_group_id
        from category.tag_acl
        where tag_id = %s
        """,
        (int(tag_id),),
    )
    if row is None:
        return {
            "tag_id": int(tag_id),
            "read_scope": "owner",
            "read_group_id": None,
        }
    return {
        "tag_id": int(tag_id),
        "read_scope": str(row["read_scope"]),
        "read_group_id": (
            int(row["read_group_id"]) if row.get("read_group_id") is not None else None
        ),
    }


def set_tag_acl(
    conn: Any,
    tag_id: int,
    *,
    read_scope: Any,
    read_group_id: Any = None,
    updated_by: Any = None,
) -> dict[str, Any]:
    tag_id = int(tag_id)
    if not _tag_exists(conn, tag_id):
        raise ResourceNotFoundError("未找到标签")
    read_scope, read_group_id = _validate_scope(
        conn, read_scope, read_group_id, "读取范围"
    )
    updater = _validate_updated_by(conn, updated_by)
    if read_scope == "owner":
        actions.delete_tag_acl(conn, tag_id)
    else:
        actions.upsert_tag_acl(
            conn,
            tag_id=tag_id,
            read_scope=read_scope,
            read_group_id=read_group_id,
            updated_by=updater,
        )
    return get_tag_acl(conn, tag_id)


def _read_cli_password() -> str:
    if not sys.stdin.isatty():
        line = sys.stdin.readline().rstrip("\r\n")
        if not line:
            raise ValidationError("没有从标准输入读取到密码")
        return line
    first = getpass.getpass("密码：")
    second = getpass.getpass("再次输入密码：")
    if first != second:
        raise ValidationError("两次输入的密码不一致")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Manage Category web accounts and read permissions.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    owner_parser = subparsers.add_parser(
        "init-owner",
        help="create the library owner account (maximum one owner)",
    )
    owner_parser.add_argument("--username", default="owner")
    owner_parser.add_argument("--display-name", default="")
    args = parser.parse_args(argv)

    try:
        if args.command == "init-owner":
            password = _read_cli_password()
            from .operations import create_owner_account

            account = create_owner_account(
                args.username,
                password,
                args.display_name,
            )
            print(f"已创建所有者账户：{account['username']}")
            return 0
    except AccountError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
