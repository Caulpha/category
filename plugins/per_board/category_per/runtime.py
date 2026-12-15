"""In-process HTTP runtime for the bundled per web application."""

from __future__ import annotations

import importlib.util
import os
import shutil
import threading
from pathlib import Path
from typing import Any

from .migration import migrate_once, plugin_data_home

WEB_ROOT = Path(__file__).resolve().parent / "web"


def find_readplan() -> Path | None:
    env = os.environ.get("PER_READPLAN")
    if env:
        path = Path(env).expanduser()
        if path.is_file():
            return path
    candidates = [
        Path.home() / "src" / "readplan" / "readplan.py",
    ]
    package = Path(__file__).resolve().parent
    for ancestor in [package, *list(package.parents)[:8]]:
        candidates.append(ancestor / "src" / "readplan" / "readplan.py")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _load_serve_module(web_root: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, web_root / "serve.py")
    if spec is None or spec.loader is None:
        raise RuntimeError("找不到插件内置的 per 服务")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PerServer:
    """A localhost-only per server bound to an ephemeral port."""

    def __init__(self, home: str | Path | None = None, web_root: Path | None = None) -> None:
        self.home = Path(home).expanduser() if home else plugin_data_home()
        self.web_root = Path(web_root).expanduser() if web_root else WEB_ROOT
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._module: Any = None
        self.port: int | None = None
        self.report: dict[str, Any] = {}

    @property
    def url(self) -> str:
        if self.port is None:
            raise RuntimeError("per 服务尚未启动")
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> "PerServer":
        if self._server is not None:
            return self
        if not (self.web_root / "index.html").is_file():
            raise RuntimeError(f"找不到 per 页面：{self.web_root / 'index.html'}")
        self.home.mkdir(parents=True, exist_ok=True)
        self.report = migrate_once(self.home)
        module = _load_serve_module(self.web_root, f"category_per_web_{id(self)}")
        module.ROOT = self.web_root
        module.DATA = self.home / "data.json"
        module.DIARY = self.home / "diary"
        module.AUTH_ON = False
        module.PORT = 0
        readplan = find_readplan()
        if readplan is not None:
            module.READPLAN = readplan
        server = module.make_server(0)
        self.port = int(server.server_address[1])
        module.PORT = self.port
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
            name="category-per-http",
        )
        thread.start()
        self._module = module
        self._server = server
        self._thread = thread
        return self

    def stop(self) -> None:
        server = self._server
        self._server = None
        if server is None:
            return
        try:
            server.shutdown()
        finally:
            server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        self._module = None
        self.port = None


_lock = threading.Lock()
_server: PerServer | None = None


def ensure_server() -> PerServer:
    """Start the module-wide server on first use and return it."""
    global _server
    with _lock:
        if _server is None:
            candidate = PerServer()
            candidate.start()
            _server = candidate
        return _server


def shutdown_server() -> None:
    global _server
    with _lock:
        server = _server
        _server = None
    if server is not None:
        server.stop()


def reset_for_tests() -> None:
    """Forget the singleton without stopping a server started by tests."""
    global _server
    with _lock:
        _server = None
