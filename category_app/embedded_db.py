"""An app-managed PostgreSQL cluster for the desktop frontends.

The Windows build ships PostgreSQL binaries next to the executable.  On first
run the app initializes a private cluster below the user's data directory,
starts it on a free loopback port and creates the ``category`` database.  The
same manager can be used on Linux for development and tests; if the binaries
are absent, :meth:`EmbeddedPostgres.discover` returns ``None`` and the caller
falls back to an externally managed server.

The cluster is intentionally a normal PostgreSQL installation: backups,
restores and migrations keep using the regular PostgreSQL tools.  Passwords
are generated per cluster, stored in a 0600 JSON file beside the data
directory, and never passed on the command line.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator
from urllib.parse import quote

from . import paths

EMBEDDED_USER = "postgres"
EMBEDDED_DATABASE = "category"
META_FORMAT = 1
START_TIMEOUT = 30.0
STOP_TIMEOUT = 30.0


class EmbeddedDatabaseError(RuntimeError):
    """The app-managed cluster could not be initialized or started."""


@dataclass(frozen=True)
class EmbeddedInfo:
    bin_dir: Path
    data_dir: Path
    port: int
    user: str
    database: str
    password: str = field(repr=False)

    def dsn(self, database: str | None = None) -> str:
        user = quote(self.user, safe="")
        password = quote(self.password, safe="")
        name = quote(database or self.database, safe="")
        return f"postgresql://{user}:{password}@127.0.0.1:{self.port}/{name}"


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    """Serialize initdb/start between two app instances.

    ``msvcrt.locking`` and ``fcntl.flock`` release automatically when the
    process exits, so a crashed launch cannot leave a permanent lock.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    locked = False
    try:
        if os.name == "nt":  # pragma: no cover - exercised on Windows
            import msvcrt

            deadline = time.monotonic() + START_TIMEOUT
            while True:
                try:
                    os.lseek(handle, 0, os.SEEK_SET)
                    msvcrt.locking(handle, msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    # Another instance may still be initializing the cluster.
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.25)
            locked = True
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
            locked = True
        yield
    finally:
        try:
            if locked:
                if os.name == "nt":  # pragma: no cover
                    import msvcrt

                    os.lseek(handle, 0, os.SEEK_SET)
                    msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            os.close(handle)


def _tool(bin_dir: Path, name: str) -> Path:
    suffix = ".exe" if paths.WINDOWS else ""
    return bin_dir / f"{name}{suffix}"


def _run(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: float = START_TIMEOUT,
    capture: bool = True,
) -> subprocess.CompletedProcess[str]:
    creationflags = 0
    if paths.WINDOWS:  # pragma: no cover - Windows only
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        return subprocess.run(
            command,
            env=env,
            capture_output=capture,
            # pg_ctl start leaves the postgres process with the inherited
            # stdout/stderr handles.  Pipes would stay open after pg_ctl exits,
            # so the reader threads (and subprocess.run itself) would wait
            # forever.  The server log is the useful diagnostic there.
            stdout=None if capture else subprocess.DEVNULL,
            stderr=None if capture else subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=creationflags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EmbeddedDatabaseError(f"无法执行 {Path(command[0]).name}：{exc}") from exc


def _check(result: subprocess.CompletedProcess[str], action: str) -> None:
    if result.returncode == 0:
        return
    detail = (result.stderr or result.stdout or "").strip()
    if len(detail) > 3000:
        detail = detail[-3000:]
    raise EmbeddedDatabaseError(
        f"{action}失败（退出码 {result.returncode}）：{detail or '没有输出'}"
    )


def _port_free(port: int) -> bool:
    if not 0 < port < 65536:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_postmaster_port(data_dir: Path) -> int | None:
    pid_file = data_dir / "postmaster.pid"
    try:
        lines = pid_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if len(lines) < 4:
        return None
    try:
        port = int(lines[3].strip())
    except ValueError:
        return None
    return port if 0 < port < 65536 else None


def _read_meta(path: Path, bin_dir: Path, data_dir: Path) -> EmbeddedInfo:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise EmbeddedDatabaseError(f"无法读取内置数据库连接信息：{path}") from exc
    except json.JSONDecodeError as exc:
        raise EmbeddedDatabaseError(f"内置数据库连接信息损坏：{path}") from exc
    if not isinstance(raw, dict) or raw.get("format") != META_FORMAT:
        raise EmbeddedDatabaseError(f"不支持的内置数据库连接信息：{path}")
    password = raw.get("password")
    port = raw.get("port")
    if not isinstance(password, str) or not password:
        raise EmbeddedDatabaseError(f"内置数据库连接信息缺少密码：{path}")
    if not isinstance(port, int) or not 0 < port < 65536:
        raise EmbeddedDatabaseError(f"内置数据库连接信息缺少端口：{path}")
    user = raw.get("user") if isinstance(raw.get("user"), str) else EMBEDDED_USER
    database = (
        raw.get("database") if isinstance(raw.get("database"), str) else EMBEDDED_DATABASE
    )
    return EmbeddedInfo(
        bin_dir=bin_dir,
        data_dir=data_dir,
        port=port,
        user=user,
        database=database,
        password=password,
    )


def _write_meta(path: Path, info: EmbeddedInfo) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": META_FORMAT,
        "port": info.port,
        "user": info.user,
        "database": info.database,
        "password": info.password,
    }
    fd, temporary = tempfile.mkstemp(
        dir=str(path.parent), prefix=".pgsql-connection-", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


class EmbeddedPostgres:
    """Initialize, start and inspect a private PostgreSQL cluster."""

    def __init__(
        self,
        bin_dir: Path | str,
        data_dir: Path | str,
        *,
        user: str = EMBEDDED_USER,
        database: str = EMBEDDED_DATABASE,
    ) -> None:
        self.bin_dir = Path(bin_dir)
        self.data_dir = Path(data_dir)
        self.user = user
        self.database = database
        self._info: EmbeddedInfo | None = None
        self._log_path = paths.postgres_log_path()

    @classmethod
    def discover(cls) -> "EmbeddedPostgres | None":
        bin_dir = paths.find_postgres_bin()
        if not bin_dir:
            return None
        return cls(Path(bin_dir), paths.postgres_data_dir())

    @classmethod
    def is_available(cls) -> bool:
        return paths.find_postgres_bin() is not None

    @property
    def meta_path(self) -> Path:
        return self.data_dir.with_name(self.data_dir.name + "-connection.json")

    @property
    def initialized(self) -> bool:
        return (self.data_dir / "PG_VERSION").is_file()

    @property
    def dsn(self) -> str:
        if self._info is None:
            raise EmbeddedDatabaseError("内置数据库尚未启动")
        return self._info.dsn()

    def status(self) -> tuple[bool, int | None]:
        """Return ``(running, port)`` without starting the cluster."""
        if not self.initialized:
            return False, None
        result = _run(
            [_tool(self.bin_dir, "pg_ctl"), "status", "-D", str(self.data_dir)],
            timeout=10,
        )
        if result.returncode != 0:
            return False, None
        return True, _read_postmaster_port(self.data_dir)

    def _admin_dsn(self, info: EmbeddedInfo) -> str:
        return info.dsn("postgres")

    def _wait_ready(self, info: EmbeddedInfo, deadline: float) -> None:
        import psycopg

        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                with psycopg.connect(
                    self._admin_dsn(info), connect_timeout=2, autocommit=True
                ) as conn:
                    conn.execute("select 1")
                return
            except Exception as exc:  # psycopg raises several subclasses
                last = exc
                time.sleep(0.25)
        log_tail = ""
        try:
            log_tail = self._log_path.read_text(
                encoding="utf-8", errors="replace"
            )[-2000:]
        except OSError:
            pass
        raise EmbeddedDatabaseError(
            f"内置 PostgreSQL 启动后仍无法连接：{last}"
            + (f"\n日志：{log_tail}" if log_tail else "")
        )

    def _ensure_database(self, info: EmbeddedInfo) -> None:
        import psycopg
        from psycopg import sql

        with psycopg.connect(
            self._admin_dsn(info), connect_timeout=5, autocommit=True
        ) as conn:
            exists = conn.execute(
                "select 1 from pg_database where datname = %s", (self.database,)
            ).fetchone()
            if exists:
                return
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.database)))

    def _initdb(self, password: str) -> None:
        parent = self.data_dir.parent
        parent.mkdir(parents=True, exist_ok=True)
        if self.data_dir.exists() and any(self.data_dir.iterdir()):
            raise EmbeddedDatabaseError(
                f"内置数据库目录非空且不是 PostgreSQL 集群：{self.data_dir}"
            )
        password_file = parent / f".pg-password-{secrets.token_hex(6)}"
        try:
            password_file.write_text(password + "\n", encoding="utf-8")
            os.chmod(password_file, 0o600)
            result = _run(
                [
                    str(_tool(self.bin_dir, "initdb")),
                    "-D",
                    str(self.data_dir),
                    "-U",
                    self.user,
                    "-A",
                    "scram-sha-256",
                    "--pwfile",
                    str(password_file),
                    "--encoding",
                    "UTF8",
                    "--locale",
                    "C",
                ],
                timeout=120,
            )
        finally:
            password_file.unlink(missing_ok=True)
        _check(result, "初始化内置 PostgreSQL")
        if not self.initialized:
            raise EmbeddedDatabaseError(
                f"initdb 未生成有效集群：{self.data_dir}"
            )
        # A private desktop cluster only listens on loopback and must not
        # depend on a system-wide Unix socket directory (often not writable).
        with (self.data_dir / "postgresql.conf").open("a", encoding="utf-8") as handle:
            handle.write(
                "\n# category embedded cluster\n"
                "listen_addresses = '127.0.0.1'\n"
                "unix_socket_directories = ''\n"
            )

    def _start_server(self, port: int) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        result = _run(
            [
                str(_tool(self.bin_dir, "pg_ctl")),
                "start",
                "-D",
                str(self.data_dir),
                "-l",
                str(self._log_path),
                "-o",
                f"-p {port} -h 127.0.0.1",
                "-w",
                "-t",
                str(int(START_TIMEOUT)),
            ],
            timeout=START_TIMEOUT + 15,
            capture=False,
        )
        if result.returncode != 0:
            tail = ""
            try:
                tail = self._log_path.read_text(
                    encoding="utf-8", errors="replace"
                )[-2000:]
            except OSError:
                pass
            raise EmbeddedDatabaseError(
                f"启动内置 PostgreSQL 失败（退出码 {result.returncode}）"
                + (f"\n日志：{tail}" if tail else "")
            )

    def start(self) -> str:
        """Ensure the cluster is running and return the application DSN."""
        if not _tool(self.bin_dir, "pg_ctl").is_file():
            raise EmbeddedDatabaseError(f"找不到 pg_ctl：{self.bin_dir}")
        lock_path = self.data_dir.with_name(self.data_dir.name + ".lock")
        with _exclusive_lock(lock_path):
            if not self.initialized:
                password = secrets.token_urlsafe(24)
                self._initdb(password)
                info = EmbeddedInfo(
                    bin_dir=self.bin_dir,
                    data_dir=self.data_dir,
                    port=_free_port(),
                    user=self.user,
                    database=self.database,
                    password=password,
                )
                _write_meta(self.meta_path, info)
            else:
                info = _read_meta(self.meta_path, self.bin_dir, self.data_dir)

            running, running_port = self.status()
            if running:
                port = running_port or info.port
                if port != info.port:
                    info = EmbeddedInfo(
                        bin_dir=info.bin_dir,
                        data_dir=info.data_dir,
                        port=port,
                        user=info.user,
                        database=info.database,
                        password=info.password,
                    )
                    _write_meta(self.meta_path, info)
                self._wait_ready(info, time.monotonic() + 5)
                self._ensure_database(info)
                self._info = info
                return info.dsn()

            port = info.port if _port_free(info.port) else _free_port()
            if port != info.port:
                info = EmbeddedInfo(
                    bin_dir=info.bin_dir,
                    data_dir=info.data_dir,
                    port=port,
                    user=info.user,
                    database=info.database,
                    password=info.password,
                )
                _write_meta(self.meta_path, info)
            self._start_server(port)
            self._wait_ready(info, time.monotonic() + START_TIMEOUT)
            self._ensure_database(info)
            self._info = info
            return info.dsn()

    def stop(self) -> None:
        """Stop the cluster if it is running; safe to call repeatedly."""
        if not self.initialized:
            return
        running, _ = self.status()
        if not running:
            return
        result = _run(
            [
                str(_tool(self.bin_dir, "pg_ctl")),
                "stop",
                "-D",
                str(self.data_dir),
                "-m",
                "fast",
                "-w",
                "-t",
                str(int(STOP_TIMEOUT)),
            ],
            timeout=STOP_TIMEOUT + 15,
        )
        _check(result, "停止内置 PostgreSQL")


def start_embedded() -> tuple[str, EmbeddedPostgres]:
    """Convenience wrapper used by the Tk startup path."""
    manager = EmbeddedPostgres.discover()
    if manager is None:
        raise EmbeddedDatabaseError("当前安装没有内置 PostgreSQL 二进制")
    return manager.start(), manager
