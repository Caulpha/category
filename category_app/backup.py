"""Create a self-contained local backup of the knowledge library.

A backup contains a PostgreSQL custom-format dump plus the managed file
root, file history, semantic vectors, and the SQLite databases owned by
plugins.  The application database is the only thing that cannot be
reconstructed from the file tree, so the dump is written first into a
staging directory.  The staging directory is renamed into place only after
every component has been copied successfully.

The DSN password is passed to ``pg_dump`` through ``PGPASSWORD`` rather than
the command line, so it never appears in ``ps`` output.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

from psycopg.conninfo import conninfo_to_dict

from . import db, diagnostics, history, paths, semantic, service

FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
DUMP_NAME = "database.dump"


class BackupError(RuntimeError):
    """A local backup could not be created."""


@dataclass(frozen=True)
class BackupResult:
    path: Path
    dump_bytes: int
    file_count: int
    history_count: int
    vector_count: int
    total_bytes: int
    plugin_count: int = 0


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError:
        return False
    return True


def _unique_directory(parent: Path, stamp: str) -> Path:
    candidate = parent / f"category-backup-{stamp}"
    if not candidate.exists():
        return candidate
    index = 2
    while True:
        candidate = parent / f"category-backup-{stamp}-{index}"
        if not candidate.exists():
            return candidate
        index += 1


def _count_files(root: Path) -> int:
    if not root.exists():
        return 0
    return sum(1 for item in root.rglob("*") if item.is_file() or item.is_symlink())


def _tree_bytes(root: Path) -> int:
    if not root.exists():
        return 0
    total = 0
    for item in root.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _plugin_databases(root: Path) -> list[tuple[Path, Path]]:
    if not root.is_dir():
        return []
    found: list[tuple[Path, Path]] = []
    for path in sorted(root.rglob("*.sqlite3")):
        if path.is_symlink() or not path.is_file():
            continue
        found.append((path, path.relative_to(root)))
    return found


def _snapshot_sqlite(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sqlite3.connect(source) as source_db:
            with sqlite3.connect(destination) as destination_db:
                source_db.backup(destination_db)
    except sqlite3.Error as exc:
        raise BackupError(f"无法备份插件数据库 {source.name}：{exc}") from exc


def _safe_plugin_path(value: object) -> Path:
    raw = str(value or "")
    relative = Path(raw)
    if not raw or relative.is_absolute() or ".." in relative.parts:
        raise BackupError(f"备份清单包含无效的插件数据库路径：{raw!r}")
    return relative


def _schema_versions() -> tuple[str, ...]:
    try:
        with db.connect() as conn:
            rows = db.rows(
                conn,
                "select version from category.schema_migrations order by version",
            )
    except Exception as exc:
        diagnostics.report_exception("backup._schema_versions", exc, level="warning")
        return ()
    return tuple(str(row.get("version", "")) for row in rows if row.get("version"))


def _pg_dump_command(
    dsn: str, destination: Path, executable: str
) -> tuple[list[str], dict[str, str]]:
    info = conninfo_to_dict(dsn)
    command = [
        executable,
        "--format=custom",
        "--no-owner",
        "--no-acl",
    ]
    for key, flag in (
        ("host", "--host"),
        ("port", "--port"),
        ("user", "--username"),
        ("dbname", "--dbname"),
    ):
        value = info.get(key)
        if value:
            command.extend([flag, str(value)])

    env = os.environ.copy()
    password = info.get("password")
    if password:
        env["PGPASSWORD"] = str(password)
    sslmode = info.get("sslmode")
    if sslmode:
        env["PGSSLMODE"] = str(sslmode)
    return command, env


def _run_pg_dump(dsn: str, destination: Path) -> None:
    executable = paths.find_pg_dump()
    if executable is None:
        raise BackupError("找不到 pg_dump；请安装 PostgreSQL 客户端工具")
    command, env = _pg_dump_command(dsn, destination, executable)
    try:
        with destination.open("wb") as output:
            completed = subprocess.run(
                command,
                env=env,
                stdout=output,
                stderr=subprocess.PIPE,
                text=False,
                check=False,
            )
    except OSError as exc:
        raise BackupError(f"无法启动 pg_dump：{exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or b"").decode("utf-8", "replace").strip()
        if len(detail) > 2000:
            detail = detail[-2000:]
        raise BackupError(f"pg_dump 失败（退出码 {completed.returncode}）：{detail}")
    if not destination.is_file() or destination.stat().st_size == 0:
        raise BackupError("pg_dump 没有生成有效的数据库文件")


def _copy_tree(source: Path, destination: Path) -> None:
    if not source.exists():
        return
    shutil.copytree(source, destination, dirs_exist_ok=True, symlinks=True)


def _write_manifest(path: Path, manifest: dict[str, object]) -> None:
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(payload + "\n", encoding="utf-8")
    os.replace(temporary, path)


def create_backup(
    destination: str | Path,
    *,
    dsn: str | None = None,
    managed_root: str | Path | None = None,
    history_root: str | Path | None = None,
    vectors_root: str | Path | None = None,
    include_history: bool = True,
    include_vectors: bool = True,
    include_plugins: bool = True,
    plugins_root: str | Path | None = None,
    pg_dump_runner: Callable[[str, Path], None] | None = None,
    schema_versions: Sequence[str] | None = None,
) -> BackupResult:
    """Create a timestamped backup directory below *destination*.

    *destination* is the parent directory chosen by the user.  A new
    ``category-backup-YYYYmmdd-HHMMSS`` directory is created inside it.
    The operation is staged and only becomes visible under its final name
    after all components have been copied.
    """

    destination = Path(destination).expanduser()
    managed = Path(managed_root).expanduser() if managed_root else service.MANAGED_ROOT
    hist = Path(history_root).expanduser() if history_root else history.history_root()
    vectors = Path(vectors_root).expanduser() if vectors_root else semantic.vectors_root()
    plugins = Path(plugins_root).expanduser() if plugins_root else paths.plugin_data_root()

    roots = (managed, hist, vectors, plugins) if include_plugins else (managed, hist, vectors)
    for root in roots:
        if _is_within(destination, root):
            raise BackupError("备份目录不能位于受管文件、历史、向量或插件数据目录内")

    destination.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    final = _unique_directory(destination, stamp)
    staging = Path(tempfile.mkdtemp(prefix=".category-backup-", dir=str(destination)))
    plugin_databases: list[dict[str, object]] = []
    try:
        dump = staging / DUMP_NAME
        runner = pg_dump_runner or _run_pg_dump
        runner(dsn or db.dsn(), dump)
        if not dump.is_file() or dump.stat().st_size == 0:
            raise BackupError("数据库备份文件为空")

        contents: list[str] = [DUMP_NAME]
        _copy_tree(managed, staging / "files")
        contents.append("files")
        if include_history:
            _copy_tree(hist, staging / "history")
            if (staging / "history").exists():
                contents.append("history")
        if include_vectors:
            _copy_tree(vectors, staging / "vectors")
            if (staging / "vectors").exists():
                contents.append("vectors")
        if include_plugins:
            for source_path, relative in _plugin_databases(plugins):
                snapshot = staging / "plugins" / relative
                _snapshot_sqlite(source_path, snapshot)
                plugin_databases.append(
                    {
                        "path": relative.as_posix(),
                        "bytes": snapshot.stat().st_size,
                        "sha256": _sha256(snapshot),
                    }
                )
            if plugin_databases:
                contents.append("plugins")

        versions = tuple(schema_versions) if schema_versions is not None else _schema_versions()
        manifest = {
            "format": FORMAT_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "application": "category",
            "schema_versions": list(versions),
            "contents": contents,
            "counts": {
                "files": _count_files(staging / "files"),
                "history": _count_files(staging / "history"),
                "vectors": _count_files(staging / "vectors"),
                "plugins": len(plugin_databases),
            },
            "plugin_databases": plugin_databases,
            "database_sha256": _sha256(dump),
            "database_bytes": dump.stat().st_size,
        }
        _write_manifest(staging / MANIFEST_NAME, manifest)
        os.replace(staging, final)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    return BackupResult(
        path=final,
        dump_bytes=(final / DUMP_NAME).stat().st_size,
        file_count=_count_files(final / "files"),
        history_count=_count_files(final / "history"),
        vector_count=_count_files(final / "vectors"),
        total_bytes=_tree_bytes(final),
        plugin_count=len(plugin_databases),
    )


@dataclass(frozen=True)
class RestoreResult:
    path: Path
    database_restored: bool
    files_restored: bool
    history_restored: bool
    vectors_restored: bool
    plugins_restored: bool = False


def verify_backup(
    backup_dir: str | Path, *, checksum: bool = True
) -> dict[str, object]:
    """Validate a backup directory and return its manifest."""
    root = Path(backup_dir).expanduser()
    manifest_path = root / MANIFEST_NAME
    dump = root / DUMP_NAME
    if not manifest_path.is_file():
        raise BackupError(f"备份缺少 {MANIFEST_NAME}：{root}")
    if not dump.is_file():
        raise BackupError(f"备份缺少 {DUMP_NAME}：{root}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError(f"无法读取备份清单：{exc}") from exc
    if not isinstance(manifest, dict):
        raise BackupError("备份清单格式无效")
    if manifest.get("format") != FORMAT_VERSION:
        raise BackupError(f"不支持的备份格式：{manifest.get('format')!r}")
    expected = manifest.get("database_sha256")
    if checksum and expected and _sha256(dump) != expected:
        raise BackupError("database.dump 校验失败，备份可能已损坏")
    plugin_entries = manifest.get("plugin_databases", [])
    if not isinstance(plugin_entries, list):
        raise BackupError("备份清单中的插件数据库列表无效")
    for entry in plugin_entries:
        if not isinstance(entry, dict):
            raise BackupError("备份清单中的插件数据库条目无效")
        relative = _safe_plugin_path(entry.get("path"))
        plugin_file = root / "plugins" / relative
        if not plugin_file.is_file():
            raise BackupError(f"备份缺少插件数据库：{relative}")
        expected_plugin = entry.get("sha256")
        if checksum and expected_plugin and _sha256(plugin_file) != expected_plugin:
            raise BackupError(f"插件数据库 {relative} 校验失败，备份可能已损坏")
    return manifest


def _pg_restore_command(
    dsn: str, source: Path, executable: str
) -> tuple[list[str], dict[str, str]]:
    info = conninfo_to_dict(dsn)
    command = [
        executable,
        "--clean",
        "--if-exists",
        "--no-owner",
        "--no-acl",
        "--single-transaction",
        "--dbname",
        str(info.get("dbname") or ""),
    ]
    for key, flag in (
        ("host", "--host"),
        ("port", "--port"),
        ("user", "--username"),
    ):
        value = info.get(key)
        if value:
            command.extend([flag, str(value)])
    command.append(str(source))
    env = os.environ.copy()
    password = info.get("password")
    if password:
        env["PGPASSWORD"] = str(password)
    sslmode = info.get("sslmode")
    if sslmode:
        env["PGSSLMODE"] = str(sslmode)
    return command, env


def _run_pg_restore(dsn: str, source: Path) -> None:
    executable = paths.find_pg_restore()
    if executable is None:
        raise BackupError("找不到 pg_restore；请安装 PostgreSQL 客户端工具")
    command, env = _pg_restore_command(dsn, source, executable)
    try:
        completed = subprocess.run(
            command,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise BackupError(f"无法启动 pg_restore：{exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        if len(detail) > 2000:
            detail = detail[-2000:]
        raise BackupError(f"pg_restore 失败（退出码 {completed.returncode}）：{detail}")


def _replace_tree(source: Path, target: Path) -> None:
    if not source.is_dir():
        raise BackupError(f"备份缺少目录：{source}")
    target.mkdir(parents=True, exist_ok=True)
    for child in list(target.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.copytree(source, target, dirs_exist_ok=True, symlinks=True)


def restore_backup(
    backup_dir: str | Path,
    *,
    dsn: str | None = None,
    managed_root: str | Path | None = None,
    history_root: str | Path | None = None,
    vectors_root: str | Path | None = None,
    restore_database: bool = True,
    restore_files: bool = True,
    restore_history: bool = True,
    restore_vectors: bool = True,
    restore_plugins: bool = True,
    plugins_root: str | Path | None = None,
    pg_restore_runner: Callable[[str, Path], None] | None = None,
) -> RestoreResult:
    """Restore a backup into the local library.

    The caller is responsible for stopping the application and creating a
    safety backup first.  The database is restored before the file trees.
    """
    root = Path(backup_dir).expanduser()
    manifest = verify_backup(root)
    contents = set(manifest.get("contents") or [])
    managed = Path(managed_root).expanduser() if managed_root else service.MANAGED_ROOT
    hist = Path(history_root).expanduser() if history_root else history.history_root()
    vectors = Path(vectors_root).expanduser() if vectors_root else semantic.vectors_root()
    plugins = Path(plugins_root).expanduser() if plugins_root else paths.plugin_data_root()

    if restore_database:
        runner = pg_restore_runner or _run_pg_restore
        runner(dsn or db.dsn(), root / DUMP_NAME)

    files_restored = False
    if restore_files and "files" in contents:
        _replace_tree(root / "files", managed)
        files_restored = True
    history_restored = False
    if restore_history and "history" in contents:
        _replace_tree(root / "history", hist)
        history_restored = True
    vectors_restored = False
    if restore_vectors and "vectors" in contents:
        _replace_tree(root / "vectors", vectors)
        vectors_restored = True
    plugins_restored = False
    plugin_entries = manifest.get("plugin_databases", [])
    if restore_plugins and isinstance(plugin_entries, list):
        for entry in plugin_entries:
            if not isinstance(entry, dict):
                continue
            relative = _safe_plugin_path(entry.get("path"))
            source = root / "plugins" / relative
            if not source.is_file():
                raise BackupError(f"备份缺少插件数据库：{relative}")
            target = plugins / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".restore.tmp")
            try:
                shutil.copy2(source, temporary)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm", "-journal"):
                target.with_name(target.name + suffix).unlink(missing_ok=True)
            plugins_restored = True

    return RestoreResult(
        path=root,
        database_restored=bool(restore_database),
        files_restored=files_restored,
        history_restored=history_restored,
        vectors_restored=vectors_restored,
        plugins_restored=plugins_restored,
    )


def restore_request_path(config_file: str | Path) -> Path:
    return Path(config_file).expanduser().parent / "restore-request.json"


def write_restore_request(config_file: str | Path, backup_dir: str | Path) -> Path:
    path = restore_request_path(config_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "backup": str(Path(backup_dir).expanduser().resolve()),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def read_restore_request(config_file: str | Path) -> Path | None:
    path = restore_request_path(config_file)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError(f"无法读取恢复请求：{path}") from exc
    backup_value = raw.get("backup") if isinstance(raw, dict) else None
    if not isinstance(backup_value, str) or not backup_value:
        raise BackupError(f"恢复请求格式无效：{path}")
    return Path(backup_value).expanduser()


def clear_restore_request(config_file: str | Path) -> None:
    restore_request_path(config_file).unlink(missing_ok=True)
