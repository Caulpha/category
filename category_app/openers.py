"""打开文件：应用层 opener 配置优先，否则交给系统默认程序。"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Config


class OpenError(Exception):
    def __init__(self, message: str, command: str | None = None) -> None:
        super().__init__(message)
        self.command = command


@dataclass
class Result:
    ok: bool
    label: str
    command: str | None = None


def _substitute(command: str, path: Path) -> list[str]:
    parts = shlex.split(command)
    has_file = False
    out: list[str] = []
    for part in parts:
        if "%f" in part:
            has_file = True
            out.append(part.replace("%f", str(path)))
        else:
            out.append(part)
    if not has_file:
        out.append(str(path))
    return out


def _spawn(argv: list[str], command: str) -> None:
    if not argv:
        raise OpenError("opener 命令为空", command)
    exe = shutil.which(argv[0])
    if exe is None:
        raise OpenError(f"找不到程序：{argv[0]}", command)
    try:
        proc = subprocess.Popen(
            [exe, *argv[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        raise OpenError(f"启动失败：{exc}", command) from exc
    try:
        code = proc.wait(timeout=0.4)
    except subprocess.TimeoutExpired:
        return
    if code != 0:
        detail = ""
        if proc.stderr is not None:
            try:
                detail = proc.stderr.read().decode("utf-8", "replace").strip()
            except OSError:
                detail = ""
        message = f"程序退出码 {code}"
        if detail:
            message += f"：{detail[:400]}"
        raise OpenError(message, command)


def _launch_app(app_id: str, path: Path, label: str | None) -> Result:
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        from gi.repository import Gio, GLib
    except (ImportError, ValueError) as exc:
        raise OpenError("当前平台不支持 desktop app_id，请配置 command", app_id) from exc
    info = Gio.DesktopAppInfo.new(app_id)
    if info is None:
        raise OpenError(f"找不到应用：{app_id}", app_id)
    try:
        info.launch([Gio.File.new_for_path(str(path))], None)
    except GLib.Error as exc:
        raise OpenError(f"启动失败：{exc.message}", app_id) from exc
    return Result(True, label or info.get_display_name() or app_id, app_id)


def system_open(path: Path) -> Result:
    if os.name == "nt":
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError as exc:
            raise OpenError(f"启动失败：{exc}", "os.startfile") from exc
        return Result(True, "系统默认程序", "os.startfile")
    _spawn(["xdg-open", str(path)], "xdg-open")
    return Result(True, "系统默认程序", "xdg-open")


def open_path(path: Path, mime: str | None, config: Config) -> Result:
    """按优先级尝试 opener；全部失败时抛 OpenError，由 UI 询问回退。"""
    path = Path(path).expanduser()
    if not path.exists():
        raise OpenError(f"文件不存在：{path}")
    entries = config.openers_for(mime, path.suffix)
    if not entries:
        return system_open(path)
    errors: list[str] = []
    for entry in entries:
        if entry.get("app_id"):
            try:
                return _launch_app(entry["app_id"], path, entry.get("label"))
            except OpenError as exc:
                errors.append(str(exc))
                continue
        if entry.get("command"):
            command = entry["command"]
            try:
                _spawn(_substitute(command, path), command)
            except OpenError as exc:
                errors.append(str(exc))
                continue
            return Result(True, entry.get("label") or command, command)
        # 明确留空的条目：交给系统默认程序
        return system_open(path)
    raise OpenError("；".join(errors) or "没有可用的 opener")
