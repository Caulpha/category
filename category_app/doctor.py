"""Environment checks for ``category --doctor``."""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import urlsplit, urlunsplit

from . import __version__, config, db, migrate, paths, service


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # ok / warn / fail
    detail: str
    required: bool = True


def redact_dsn(dsn: str) -> str:
    try:
        parts = urlsplit(dsn)
    except ValueError:
        return "<invalid DSN>"
    if parts.password is None:
        return dsn
    netloc = parts.netloc.replace(f":{parts.password}@", ":***@", 1)
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def _binary(name: str, *, required: bool, hint: str) -> Check:
    found = shutil.which(name)
    if found:
        return Check(name, "ok", found, required=required)
    return Check(name, "fail" if required else "warn", hint, required=required)


def _python() -> Check:
    if sys.version_info >= (3, 12):
        return Check("python", "ok", sys.version.split()[0])
    return Check("python", "fail", "需要 Python 3.12 或更高", required=True)


def _modules() -> Check:
    import importlib.util

    missing = [
        name
        for name in ("psycopg", "markdown_it", "PIL")
        if importlib.util.find_spec(name) is None
    ]
    if missing:
        return Check("Python packages", "fail", "缺少：" + ", ".join(missing))
    return Check("Python packages", "ok", "psycopg, markdown-it-py, Pillow")


def _tkinter() -> Check:
    try:
        import tkinter  # noqa: F401
    except Exception as exc:
        return Check("Tkinter", "fail", f"无法导入：{exc}")
    return Check("Tkinter", "ok", "Python 标准库 Tk")


def _pg_dump() -> Check:
    found = paths.find_pg_dump()
    if found:
        return Check("pg_dump", "ok", found)
    return Check("pg_dump", "fail", "安装 PostgreSQL，或设置 CATEGORY_PG_DUMP")


def _embedded_postgres() -> Check:
    from . import embedded_db

    bin_dir = paths.find_postgres_bin()
    if not bin_dir:
        return Check(
            "内置 PostgreSQL",
            "warn",
            "未捆绑；将使用外部 PostgreSQL",
            required=False,
        )
    manager = embedded_db.EmbeddedPostgres(Path(bin_dir), paths.postgres_data_dir())
    running, port = manager.status()
    if running:
        return Check("内置 PostgreSQL", "ok", f"{bin_dir}（端口 {port}）")
    return Check(
        "内置 PostgreSQL",
        "ok",
        f"{bin_dir}（尚未初始化或未启动）",
        required=False,
    )


def _gtk() -> Check:
    vendor = paths.PACKAGE_DIR / "vendor" / "girepository-1.0"
    if vendor.is_dir():
        old = os.environ.get("GI_TYPELIB_PATH")
        os.environ["GI_TYPELIB_PATH"] = str(vendor) + (
            os.pathsep + old if old else ""
        )
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk  # noqa: F401
    except Exception as exc:  # pragma: no cover - depends on host packages
        return Check("GTK 4", "fail", f"无法导入：{exc}")
    return Check("GTK 4", "ok", "PyGObject + Gtk 4")


def _webkit() -> Check:
    try:
        import gi

        gi.require_version("WebKit", "6.0")
        from gi.repository import WebKit  # noqa: F401
    except Exception as exc:  # pragma: no cover
        return Check("WebKit 6", "fail", f"无法导入：{exc}")
    return Check("WebKit 6", "ok", "WebKitGTK 6.0")


def _gtksource() -> Check:
    try:
        import gi

        gi.require_version("GtkSource", "5")
        from gi.repository import GtkSource  # noqa: F401
    except Exception as exc:  # pragma: no cover
        return Check("GtkSource 5", "fail", f"无法导入：{exc}")
    return Check("GtkSource 5", "ok", "GtkSourceView 5")


def _database() -> list[Check]:
    dsn = db.dsn()
    label = redact_dsn(dsn)
    try:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(dsn, connect_timeout=3, row_factory=dict_row) as conn:
            conn.execute("select 1")
            try:
                state = migrate.status(conn)
            except Exception as exc:
                return [
                    Check("database", "ok", label),
                    Check("migrations", "warn", f"尚未初始化：{exc}", required=False),
                ]
    except Exception as exc:
        return [Check("database", "fail", f"{label}：{exc}")]
    applied = state.get("applied", [])
    pending = state.get("pending", [])
    detail = f"{len(applied)} applied"
    if pending:
        return [
            Check("database", "ok", label),
            Check("migrations", "warn", f"{detail}, {len(pending)} pending", required=False),
        ]
    return [
        Check("database", "ok", label),
        Check("migrations", "ok", detail),
    ]


def _paths() -> list[Check]:
    checks: list[Check] = []
    cfg_path = config.config_path()
    checks.append(
        Check(
            "config",
            "ok" if os.access(cfg_path.parent, os.W_OK) or not cfg_path.parent.exists() else "fail",
            str(cfg_path),
        )
    )
    checks.append(Check("data", "ok", str(service.MANAGED_ROOT)))
    checks.append(Check("migrations dir", "ok" if paths.migrations_dir().is_dir() else "fail", str(paths.migrations_dir())))
    return checks


def collect_checks() -> list[Check]:
    if paths.WINDOWS:
        checks = [_python(), _modules(), _tkinter()]
    else:
        checks = [_python(), _modules(), _gtk(), _webkit(), _gtksource()]
    checks.extend(
        [
            _pg_dump(),
            _embedded_postgres(),
            _binary("psql", required=False, hint="可选：命令行数据库检查"),
            _binary("ffmpeg", required=False, hint="可选：生成视频预览代理"),
            _binary("pdftotext", required=False, hint="可选：PDF 导入"),
        ]
    )
    checks.extend(_paths())
    checks.extend(_database())
    return checks


def render(checks: Iterable[Check]) -> str:
    items = list(checks)
    lines = [f"category {__version__}"]
    for check in items:
        lines.append(f"[{check.status}] {check.name}: {check.detail}")
    failures = [check for check in items if check.required and check.status == "fail"]
    lines.append("doctor: fail" if failures else "doctor: ok")
    return "\n".join(lines)


def _write_report(text: str) -> None:
    """Write UTF-8 even when Windows inherited a legacy console code page."""
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except UnicodeEncodeError:
        sys.stdout.flush()
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer is None:
            sys.stdout.write(text.encode("ascii", "replace").decode("ascii") + "\n")
            sys.stdout.flush()
        else:
            buffer.write((text + "\n").encode("utf-8", "replace"))
            buffer.flush()


def main() -> int:
    checks = collect_checks()
    _write_report(render(checks))
    return 1 if any(c.required and c.status == "fail" for c in checks) else 0
