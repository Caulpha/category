"""应用层配置（XDG JSON）。

数据库不保存任何界面或 opener 状态；这些内容全部落在
``~/.config/category/config.json``（可用 ``CATEGORY_CONFIG`` 覆盖）。

默认值刻意保持为空：opener 为空表示「交给系统默认程序」，
虚根列表为空表示还没有打开过任何虚目录。
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

TOP_K_MIN = 5
TOP_K_MAX = 30
TOP_K_DEFAULT = 10
BACKENDS = ("local", "remote")


class ConfigError(Exception):
    """配置文件无法读取或结构非法。"""


def config_path() -> Path:
    override = os.environ.get("CATEGORY_CONFIG")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".config"
    return root / "category" / "config.json"


def _defaults() -> dict[str, Any]:
    return {
        "version": 1,
        "semantic": {
            "enabled": False,
            "backend": "local",
            "model": "bge-small-zh-v1.5",
            "top_k": TOP_K_DEFAULT,
            "indexed": False,
        },
        "openers": [],
        "real_roots": [],
        "virtual_roots": [],
        "search_trees": [],
        "ui": {"width": 1200, "height": 800},
    }


def _merge(base: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in raw.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _clamp_top_k(value: Any) -> int:
    try:
        k = int(value)
    except (TypeError, ValueError):
        return TOP_K_DEFAULT
    return max(TOP_K_MIN, min(TOP_K_MAX, k))


class Config:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path).expanduser() if path else config_path()
        self.data: dict[str, Any] = _defaults()
        self.load()

    # -- 读写 ---------------------------------------------------------
    def load(self) -> None:
        if not self.path.exists():
            self.data = _defaults()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigError(f"无法读取配置：{self.path}") from exc
        except json.JSONDecodeError as exc:
            raise ConfigError(f"配置不是合法 JSON：{self.path}（第 {exc.lineno} 行）") from exc
        if not isinstance(raw, dict):
            raise ConfigError(f"配置顶层必须是对象：{self.path}")
        self.data = _merge(_defaults(), raw)
        self._validate()

    @staticmethod
    def _persistable(value):
        """去掉运行期的父子互指与下划线私有字段，避免 json 循环引用。"""
        if isinstance(value, dict):
            return {
                key: Config._persistable(item)
                for key, item in value.items()
                if key != "parent_node" and not str(key).startswith("_")
            }
        if isinstance(value, (list, tuple)):
            return [Config._persistable(item) for item in value]
        return value

    def save(self) -> None:
        self._validate()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".config-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._persistable(self.data), handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # -- 校验 ---------------------------------------------------------
    def _validate(self) -> None:
        semantic = self.data.setdefault("semantic", {})
        if semantic.get("backend") not in BACKENDS:
            semantic["backend"] = "local"
        if not isinstance(semantic.get("model"), str) or not semantic["model"]:
            semantic["model"] = "bge-small-zh-v1.5"
        semantic["top_k"] = _clamp_top_k(semantic.get("top_k"))
        semantic["enabled"] = bool(semantic.get("enabled"))

        openers = self.data.setdefault("openers", [])
        if not isinstance(openers, list):
            openers = []
        clean: list[dict[str, str]] = []
        for item in openers:
            if not isinstance(item, dict) or not isinstance(item.get("mime"), str):
                continue
            mime = item["mime"].strip().lower()
            if not mime:
                continue
            command = item.get("command")
            if command is not None and not isinstance(command, str):
                continue
            entry = {"mime": mime, "command": command}
            if isinstance(item.get("label"), str):
                entry["label"] = item["label"]
            if isinstance(item.get("app_id"), str) and item["app_id"].strip():
                entry["app_id"] = item["app_id"].strip()
            clean.append(entry)
        self.data["openers"] = clean

        real = self.data.setdefault("real_roots", [])
        clean_real: list[str] = []
        for item in real if isinstance(real, list) else []:
            if isinstance(item, str) and item.strip():
                path = str(Path(item).expanduser().resolve())
                if path not in clean_real:
                    clean_real.append(path)
        self.data["real_roots"] = clean_real

        roots = self.data.setdefault("virtual_roots", [])
        seen: set[int] = set()
        unique: list[int] = []
        for root in roots if isinstance(roots, list) else []:
            if isinstance(root, int) and root not in seen:
                seen.add(root)
                unique.append(root)
        self.data["virtual_roots"] = unique

        if not isinstance(self.data.get("search_trees"), list):
            self.data["search_trees"] = []
        if not isinstance(self.data.get("ui"), dict):
            self.data["ui"] = {"width": 1200, "height": 800}

    # -- 实目录根 -----------------------------------------------------
    def add_real_root(self, path: Path | str) -> None:
        item = str(Path(path).expanduser().resolve())
        roots = self.data.setdefault("real_roots", [])
        if item not in roots:
            roots.append(item)

    def remove_real_root(self, path: Path | str) -> None:
        item = str(Path(path).expanduser().resolve())
        self.data["real_roots"] = [x for x in self.data.get("real_roots", []) if x != item]

    # -- 语义搜索 -----------------------------------------------------
    @property
    def top_k(self) -> int:
        return int(self.data["semantic"]["top_k"])

    @top_k.setter
    def top_k(self, value: int) -> None:
        self.data["semantic"]["top_k"] = _clamp_top_k(value)

    @property
    def semantic(self) -> dict[str, Any]:
        return self.data["semantic"]

    # -- opener -------------------------------------------------------
    def opener_for(
        self, mime: str | None, suffix: str | None = None
    ) -> dict[str, str] | None:
        """按「精确 → 扩展名 → type/* → *」返回 opener；None 表示交给系统。"""
        wanted = (mime or "").strip().lower()
        ext = (suffix or "").strip().lower().lstrip(".")
        type_wide = wanted.split("/", 1)[0] + "/*" if "/" in wanted else None
        ext_match = None
        wide_match = None
        star_match = None
        for item in self.data["openers"]:
            key = item["mime"]
            if wanted and key == wanted:
                return item
            if ext and "/" not in key and key == ext:
                ext_match = ext_match or item
            elif type_wide and key == type_wide:
                wide_match = wide_match or item
            elif key == "*":
                star_match = star_match or item
        return ext_match or wide_match or star_match

    def set_opener(
        self,
        mime: str,
        command: str | None,
        label: str | None = None,
        app_id: str | None = None,
    ) -> None:
        mime = mime.strip().lower()
        if not mime:
            raise ValueError("mime 不能为空")
        entry: dict[str, str] = {"mime": mime, "command": command}
        if label:
            entry["label"] = label
        if app_id:
            entry["app_id"] = app_id
        self.data["openers"] = [x for x in self.data["openers"] if x["mime"] != mime]
        self.data["openers"].append(entry)

    def remove_opener(self, mime: str) -> bool:
        mime = mime.strip().lower()
        before = len(self.data["openers"])
        self.data["openers"] = [x for x in self.data["openers"] if x["mime"] != mime]
        return len(self.data["openers"]) != before

    # -- 虚根 ---------------------------------------------------------
    def add_virtual_root(self, tag_id: int) -> None:
        if tag_id not in self.data["virtual_roots"]:
            self.data["virtual_roots"].append(tag_id)

    def remove_virtual_root(self, tag_id: int) -> bool:
        roots = self.data["virtual_roots"]
        if tag_id in roots:
            roots.remove(tag_id)
            return True
        return False
