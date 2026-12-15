"""Optional readplan CLI adapter.

per never stores reading progress itself; readplan remains the authority.  The
native page calls the same CLI commands the old HTTP server proxied.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()


def find_readplan() -> Path | None:
    env = os.environ.get("PER_READPLAN")
    if env:
        path = Path(env).expanduser()
        if path.is_file():
            return path
    candidates = [Path.home() / "src" / "readplan" / "readplan.py"]
    package = Path(__file__).resolve().parent
    for ancestor in [package, *list(package.parents)[:8]]:
        candidates.append(ancestor / "src" / "readplan" / "readplan.py")
    for path in candidates:
        if path.is_file():
            return path
    return None


def reading_args() -> list[str]:
    args: list[str] = []
    if os.environ.get("PER_READPLAN_PLANS"):
        args += ["--plans-dir", os.environ["PER_READPLAN_PLANS"]]
    if os.environ.get("PER_READPLAN_STATE"):
        args += ["--state-dir", os.environ["PER_READPLAN_STATE"]]
    return args


class ReadplanClient:
    def __init__(self, script: str | Path | None = None) -> None:
        self.script = Path(script).expanduser() if script else find_readplan()

    @property
    def available(self) -> bool:
        return self.script is not None and self.script.is_file()

    def call(self, args: list[str], stdin: str | None = None) -> dict[str, Any]:
        if not self.available or self.script is None:
            raise RuntimeError(f"找不到 readplan: {self.script or '未配置'}")
        cmd = [sys.executable, str(self.script), *args, *reading_args()]
        with _LOCK:
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, input=stdin, timeout=30
                )
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("readplan 超时（30 秒）") from exc
            except OSError as exc:
                raise RuntimeError(f"无法运行 readplan：{exc}") from exc
        if proc.returncode != 0:
            message = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(message or f"readplan 退出码 {proc.returncode}")
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"readplan 没有返回 JSON: {proc.stdout[:200]}") from exc
        if not isinstance(data, dict):
            raise RuntimeError("readplan 返回格式不正确")
        data.setdefault("ok", True)
        return data

    def status(self) -> dict[str, Any]:
        return self.call(["status", "--json"])

    def start(self) -> dict[str, Any]:
        return self.call(["next", "--json"])

    def answer(self, item_id: str, answer: str = "", *, force: bool = False, reason: str = "") -> dict[str, Any]:
        args = ["done", "--json", "--id", str(item_id)]
        if force:
            args += ["--force", "--reason", str(reason or "看板上强制完成")]
            return self.call(args)
        return self.call(args + ["--answer-file", "-"], stdin=str(answer or ""))

    def skip(self, item_id: str, reason: str) -> dict[str, Any]:
        reason = str(reason or "").strip()
        if not reason:
            raise RuntimeError("跳过需要一个理由")
        return self.call(["skip", "--json", "--id", str(item_id), "--reason", reason])
