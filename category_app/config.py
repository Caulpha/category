"""应用层配置（XDG JSON）。

数据库不保存任何界面或 opener 状态；这些内容全部落在
``~/.config/category/config.json``（可用 ``CATEGORY_CONFIG`` 覆盖）。

默认值刻意保持为空：opener 为空表示「交给系统默认程序」，
虚根列表为空表示还没有打开过任何虚目录。
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .editor_input import (
    AUTO_PAIR_ENABLED_DEFAULT,
    QUICK_INPUT_DEFAULT_KEY,
    QUICK_INPUT_ENABLED_DEFAULT,
    normalize_quick_input_items,
    normalize_quick_input_key,
)
from .mask import (
    MASK_COLOR_DEFAULT,
    MASK_DEFAULT_ENABLED,
    MASK_MODE_DEFAULT,
    MASK_WINDOW_DEFAULT,
    normalize_mask_mode,
    normalize_mask_window,
)
from .paths import config_dir
from .theme import THEME_DEFAULT, normalize_mode as normalize_theme_mode

TOP_K_MIN = 5
TOP_K_MAX = 30
TOP_K_DEFAULT = 10
BACKENDS = ("local", "remote")
HISTORY_VERSIONS_MIN = 3
HISTORY_VERSIONS_MAX = 100
HISTORY_VERSIONS_DEFAULT = 10
HISTORY_DAYS_MIN = 2
HISTORY_DAYS_MAX = 365
HISTORY_DAYS_DEFAULT = 7
MULTAE_HISTORY_VERSIONS_MIN = 1
MULTAE_HISTORY_VERSIONS_MAX = 20
MULTAE_HISTORY_VERSIONS_DEFAULT = 3
MULTAE_HISTORY_DAYS_MIN = 1
MULTAE_HISTORY_DAYS_MAX = 90
MULTAE_HISTORY_DAYS_DEFAULT = 7
RECENT_HIGHLIGHT_MIN = 0
RECENT_HIGHLIGHT_MAX = 50
RECENT_HIGHLIGHT_DEFAULT = 5
RECENT_HIGHLIGHT_MODES = ("timed", "persistent")
FONT_SIZE_MIN = 8
FONT_SIZE_MAX = 48
FONT_SIZE_DEFAULT = 13
NEW_FILE_FORMAT_DEFAULT = "md"
NEW_FILE_FORMATS = ("md", "markdown", "txt", "multae")
RECENT_FILES_LIMIT = 12
SHORTCUT_DEFAULTS = {
    "command_palette": "<Control>k",
    "toggle_editor": "<Control>e",
    "toggle_preview": "<Control>q",
    "toggle_left": "<Control>a",
    "toggle_right": "<Control>d",
    "refresh_page": "<Control>r",
    "insert_time": "<Control>t",
}
SHORTCUT_LABELS = {
    "command_palette": "打开命令面板",
    "toggle_editor": "收起/展开编辑页",
    "toggle_preview": "收起/展开预览",
    "toggle_left": "收起/展开左栏",
    "toggle_right": "收起/展开右栏",
    "refresh_page": "刷新当前页",
    "insert_time": "输入当前时间",
}


class ConfigError(Exception):
    """配置文件无法读取或结构非法。"""


def config_path() -> Path:
    override = os.environ.get("CATEGORY_CONFIG")
    if override:
        return Path(override).expanduser()
    return config_dir() / "config.json"


def _defaults() -> dict[str, Any]:
    return {
        "version": 1,
        "database": {
            "mode": "external",
            "dsn": "",
        },
        "editor": {
            "vim_mode": False,
            "vim_clipboard": False,
            "new_file_format": NEW_FILE_FORMAT_DEFAULT,
            "mask_default_enabled": MASK_DEFAULT_ENABLED,
            "mask_color": MASK_COLOR_DEFAULT,
            "mask_mode": MASK_MODE_DEFAULT,
            "mask_window": MASK_WINDOW_DEFAULT,
            "quick_input_enabled": QUICK_INPUT_ENABLED_DEFAULT,
            "quick_input_key": QUICK_INPUT_DEFAULT_KEY,
            "quick_input_items": [],
            "auto_pair_enabled": AUTO_PAIR_ENABLED_DEFAULT,
        },
        "multae": {
            "auto_preview": False,
            "recent_highlight_count": RECENT_HIGHLIGHT_DEFAULT,
            "recent_highlight_mode": "timed",
            "history_versions": MULTAE_HISTORY_VERSIONS_DEFAULT,
            "history_days": MULTAE_HISTORY_DAYS_DEFAULT,
        },
        "history": {
            "max_versions": HISTORY_VERSIONS_DEFAULT,
            "max_days": HISTORY_DAYS_DEFAULT,
        },
        "semantic": {
            "enabled": False,
            "backend": "local",
            "model": "bge-small-zh-v1.5",
            "api_base": "",
            "api_key": "",
            "top_k": TOP_K_DEFAULT,
            "indexed": False,
            "allow_download": False,
        },
        "quick_openers": [
            {"mime": "multae", "builtin": "multae", "label": "Multae"},
            {"mime": "md", "builtin": "carpe", "label": "Carpe"},
            {"mime": "txt", "builtin": "carpe", "label": "Carpe"},
        ],
        "shortcuts": dict(SHORTCUT_DEFAULTS),
        "plugins": {
            "notes": {
                "enabled": True,
                "copy_tags": True,
                "copy_edges": True,
                "tag_id": None,
            }
        },
        "openers": [],
        "opener_groups": [],
        "real_roots": [],
        "recent_files": [],
        "virtual_roots": [],
        "graph_roots": [],
        "graph": {
            "highlight_colors": ["#8b5cf6"],
        },
        "search_trees": [],
        "ui": {
            "width": 1200,
            "height": 800,
            "font_size": FONT_SIZE_DEFAULT,
            "theme": THEME_DEFAULT,
        },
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


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


_MIME_RE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*")
_TYPE_RE = re.compile(r"[a-z0-9][a-z0-9!#$&^_.+-]*")
_EXT_RE = re.compile(r"[a-z0-9][a-z0-9._+-]*")
_HEX_COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")


def normalize_opener_key(raw: str) -> str:
    """校验并归一化 MIME / 扩展名 / type/* / *。"""
    key = raw.strip().lower()
    if not key:
        raise ValueError("MIME 或扩展名不能为空")
    if key == "*":
        return key
    if key.startswith("."):
        key = key[1:]
    if "/" in key:
        if key.endswith("/*"):
            if _TYPE_RE.fullmatch(key[:-2]):
                return key
        elif _MIME_RE.fullmatch(key):
            return key
        raise ValueError("MIME 格式无效，应形如 text/markdown 或 text/*")
    if _EXT_RE.fullmatch(key):
        return key
    raise ValueError("扩展名只能包含字母、数字、点、下划线、加号或减号")


def validate_opener_command(raw: str | None) -> str | None:
    """校验命令；空命令表示交给系统默认程序。"""
    if raw is None:
        return None
    command = raw.strip()
    if not command:
        return None
    try:
        parts = shlex.split(command)
    except ValueError as exc:
        raise ValueError("命令引号不匹配") from exc
    if not parts:
        raise ValueError("命令不能为空")
    for part in parts:
        if "%" in part.replace("%f", ""):
            raise ValueError("命令只支持 %f 占位符")
    exe = os.path.expanduser(parts[0])
    if not (shutil.which(exe) or (os.path.isabs(exe) and os.access(exe, os.X_OK))):
        raise ValueError(f"找不到可执行程序：{parts[0]}")
    return command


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

    def database_dsn(self) -> str:
        database = self.data.get("database", {})
        if isinstance(database, dict):
            value = database.get("dsn", "")
            if isinstance(value, str):
                return value.strip()
        return ""

    def plugin_settings(self, name: str) -> dict[str, Any]:
        plugins = self.data.get("plugins", {})
        value = plugins.get(name, {}) if isinstance(plugins, dict) else {}
        return dict(value) if isinstance(value, dict) else {}

    def update_plugin_settings(self, name: str, values: dict[str, Any]) -> None:
        plugins = self.data.setdefault("plugins", {})
        if not isinstance(plugins, dict):
            plugins = {}
            self.data["plugins"] = plugins
        current = plugins.setdefault(name, {})
        if not isinstance(current, dict):
            current = {}
            plugins[name] = current
        current.update(values)
        self.save()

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
        database = self.data.setdefault("database", {})
        if not isinstance(database, dict):
            database = {}
            self.data["database"] = database
        if not isinstance(database.get("dsn"), str):
            database["dsn"] = ""

        editor = self.data.setdefault("editor", {})
        if not isinstance(editor, dict):
            editor = {}
            self.data["editor"] = editor
        editor["vim_mode"] = bool(editor.get("vim_mode", False))
        editor["vim_clipboard"] = bool(editor.get("vim_clipboard", False))
        raw_format = editor.get("new_file_format", NEW_FILE_FORMAT_DEFAULT)
        if not isinstance(raw_format, str):
            raw_format = NEW_FILE_FORMAT_DEFAULT
        raw_format = raw_format.strip().lower().lstrip(".")
        editor["new_file_format"] = raw_format if _EXT_RE.fullmatch(raw_format) else NEW_FILE_FORMAT_DEFAULT
        editor["mask_default_enabled"] = bool(
            editor.get("mask_default_enabled", MASK_DEFAULT_ENABLED)
        )
        raw_color = editor.get("mask_color", MASK_COLOR_DEFAULT)
        if not isinstance(raw_color, str) or not _HEX_COLOR_RE.fullmatch(raw_color.strip()):
            raw_color = MASK_COLOR_DEFAULT
        editor["mask_color"] = raw_color.strip().lower()
        editor["mask_mode"] = normalize_mask_mode(
            editor.get("mask_mode", MASK_MODE_DEFAULT)
        )
        editor["mask_window"] = normalize_mask_window(
            editor.get("mask_window", MASK_WINDOW_DEFAULT)
        )
        editor["quick_input_enabled"] = bool(
            editor.get("quick_input_enabled", QUICK_INPUT_ENABLED_DEFAULT)
        )
        editor["quick_input_key"] = normalize_quick_input_key(
            editor.get("quick_input_key", QUICK_INPUT_DEFAULT_KEY)
        )
        editor["quick_input_items"] = normalize_quick_input_items(
            editor.get("quick_input_items", [])
        )
        editor["auto_pair_enabled"] = bool(
            editor.get("auto_pair_enabled", AUTO_PAIR_ENABLED_DEFAULT)
        )

        plugins = self.data.setdefault("plugins", {})
        if not isinstance(plugins, dict):
            plugins = {}
            self.data["plugins"] = plugins
        notes = plugins.setdefault("notes", {})
        if not isinstance(notes, dict):
            notes = {}
            plugins["notes"] = notes
        notes["enabled"] = bool(notes.get("enabled", True))
        notes["copy_tags"] = bool(notes.get("copy_tags", True))
        notes["copy_edges"] = bool(notes.get("copy_edges", True))
        try:
            raw_tag = notes.get("tag_id")
            notes["tag_id"] = int(raw_tag) if raw_tag is not None and int(raw_tag) > 0 else None
        except (TypeError, ValueError):
            notes["tag_id"] = None

        shortcuts = self.data.setdefault("shortcuts", {})
        if not isinstance(shortcuts, dict):
            shortcuts = {}
            self.data["shortcuts"] = shortcuts
        for key, default in SHORTCUT_DEFAULTS.items():
            value = shortcuts.get(key, default)
            shortcuts[key] = value.strip() if isinstance(value, str) else default

        history = self.data.setdefault("history", {})
        if not isinstance(history, dict):
            history = {}
            self.data["history"] = history
        history["max_versions"] = _clamp_int(
            history.get("max_versions"),
            HISTORY_VERSIONS_MIN,
            HISTORY_VERSIONS_MAX,
            HISTORY_VERSIONS_DEFAULT,
        )
        history["max_days"] = _clamp_int(
            history.get("max_days"),
            HISTORY_DAYS_MIN,
            HISTORY_DAYS_MAX,
            HISTORY_DAYS_DEFAULT,
        )

        multae = self.data.setdefault("multae", {})
        if not isinstance(multae, dict):
            multae = {}
            self.data["multae"] = multae
        multae["history_versions"] = _clamp_int(
            multae.get("history_versions"),
            MULTAE_HISTORY_VERSIONS_MIN,
            MULTAE_HISTORY_VERSIONS_MAX,
            MULTAE_HISTORY_VERSIONS_DEFAULT,
        )
        multae["history_days"] = _clamp_int(
            multae.get("history_days"),
            MULTAE_HISTORY_DAYS_MIN,
            MULTAE_HISTORY_DAYS_MAX,
            MULTAE_HISTORY_DAYS_DEFAULT,
        )

        semantic = self.data.setdefault("semantic", {})
        if semantic.get("backend") not in BACKENDS:
            semantic["backend"] = "local"
        if not isinstance(semantic.get("model"), str) or not semantic["model"]:
            semantic["model"] = "bge-small-zh-v1.5"
        semantic["model"] = semantic["model"].strip() or "bge-small-zh-v1.5"
        for key in ("api_base", "api_key"):
            value = semantic.get(key)
            semantic[key] = value.strip() if isinstance(value, str) else ""
        semantic["top_k"] = _clamp_top_k(semantic.get("top_k"))
        semantic["enabled"] = bool(semantic.get("enabled"))
        semantic["allow_download"] = bool(semantic.get("allow_download"))

        multae = self.data.setdefault("multae", {})
        if not isinstance(multae, dict):
            multae = {}
            self.data["multae"] = multae
        multae["auto_preview"] = bool(multae.get("auto_preview"))
        multae["recent_highlight_count"] = _clamp_int(
            multae.get("recent_highlight_count"),
            RECENT_HIGHLIGHT_MIN,
            RECENT_HIGHLIGHT_MAX,
            RECENT_HIGHLIGHT_DEFAULT,
        )
        mode = multae.get("recent_highlight_mode")
        multae["recent_highlight_mode"] = mode if mode in RECENT_HIGHLIGHT_MODES else "timed"

        quick = self.data.setdefault("quick_openers", [])
        if not isinstance(quick, list):
            quick = []
        clean_quick: list[dict[str, str]] = []
        for item in quick:
            if not isinstance(item, dict) or not isinstance(item.get("mime"), str):
                continue
            try:
                key = normalize_opener_key(item["mime"])
            except ValueError:
                continue
            builtin = item.get("builtin")
            if builtin not in ("carpe", "multae", "external"):
                continue
            entry = {"mime": key, "builtin": builtin}
            if isinstance(item.get("label"), str) and item["label"].strip():
                entry["label"] = item["label"].strip()
            clean_quick.append(entry)
        self.data["quick_openers"] = clean_quick

        openers = self.data.setdefault("openers", [])
        if not isinstance(openers, list):
            openers = []
        clean: list[dict[str, str]] = []
        for item in openers:
            if not isinstance(item, dict) or not isinstance(item.get("mime"), str):
                continue
            try:
                mime = normalize_opener_key(item["mime"])
            except ValueError:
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
        groups_raw = self.data.setdefault("opener_groups", [])
        clean_groups: list[str] = []
        for raw in groups_raw if isinstance(groups_raw, list) else []:
            if not isinstance(raw, str):
                continue
            try:
                key = normalize_opener_key(raw)
            except ValueError:
                continue
            if key not in clean_groups:
                clean_groups.append(key)
        for item in clean:
            if item["mime"] not in clean_groups:
                clean_groups.append(item["mime"])
        grouped: dict[str, list[dict[str, str]]] = {key: [] for key in clean_groups}
        for item in clean:
            grouped[item["mime"]].append(item)
        self.data["opener_groups"] = clean_groups
        self.data["openers"] = [entry for key in clean_groups for entry in grouped[key]]

        real = self.data.setdefault("real_roots", [])
        clean_real: list[str] = []
        for item in real if isinstance(real, list) else []:
            if isinstance(item, str) and item.strip():
                path = str(Path(item).expanduser().resolve())
                if path not in clean_real:
                    clean_real.append(path)
        self.data["real_roots"] = clean_real

        recent = self.data.setdefault("recent_files", [])
        clean_recent: list[dict[str, Any]] = []
        seen_recent: set[str] = set()
        for item in recent if isinstance(recent, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                continue
            raw_path = item["path"].strip()
            if not raw_path:
                continue
            try:
                path = str(Path(raw_path).expanduser().resolve(strict=False))
            except OSError:
                continue
            if path in seen_recent:
                continue
            seen_recent.add(path)
            record: dict[str, Any] = {"path": path}
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                record["name"] = name.strip()
            try:
                file_id = int(item.get("file_id"))
            except (TypeError, ValueError):
                file_id = 0
            if file_id > 0:
                record["file_id"] = file_id
            clean_recent.append(record)
            if len(clean_recent) >= RECENT_FILES_LIMIT:
                break
        self.data["recent_files"] = clean_recent

        roots = self.data.setdefault("virtual_roots", [])
        seen: set[int] = set()
        unique: list[int] = []
        for root in roots if isinstance(roots, list) else []:
            if isinstance(root, int) and root not in seen:
                seen.add(root)
                unique.append(root)
        self.data["virtual_roots"] = unique

        # 图目录与虚目录一样是显式列表：只有用户手动添加的根才显示。
        # 旧版的“隐藏列表”(graph_hidden_tags) 不能推导出用户想保留的根，
        # 因此升级后按默认空列表处理。
        self.data.pop("graph_hidden_tags", None)
        graph_roots = self.data.setdefault("graph_roots", [])
        clean_roots: list[int] = []
        for tag_id in graph_roots if isinstance(graph_roots, list) else []:
            if isinstance(tag_id, int) and tag_id > 0 and tag_id not in clean_roots:
                clean_roots.append(tag_id)
        self.data["graph_roots"] = clean_roots

        graph = self.data.setdefault("graph", {})
        if not isinstance(graph, dict):
            graph = {}
            self.data["graph"] = graph
        colors = graph.get("highlight_colors")
        clean_colors: list[str] = []
        for item in colors if isinstance(colors, list) else []:
            if isinstance(item, str) and item.strip() and item.strip() not in clean_colors:
                clean_colors.append(item.strip())
        graph["highlight_colors"] = clean_colors

        if not isinstance(self.data.get("search_trees"), list):
            self.data["search_trees"] = []
        ui = self.data.setdefault("ui", {})
        if not isinstance(ui, dict):
            ui = {}
            self.data["ui"] = ui
        ui["font_size"] = _clamp_int(
            ui.get("font_size"), FONT_SIZE_MIN, FONT_SIZE_MAX, FONT_SIZE_DEFAULT
        )
        ui["theme"] = normalize_theme_mode(ui.get("theme"))

    # -- 最近打开 -----------------------------------------------------
    def remember_recent_file(
        self, path: Path | str, name: str | None = None, file_id: int | None = None
    ) -> bool:
        """Move an opened file to the front of the recent list.

        Returns True when the list changed.  The record stores the resolved
        path as well as the database id (when known), so the sidebar can still
        show an unregistered file after the database changes.
        """
        target = Path(path).expanduser().resolve(strict=False)
        if not target.is_file():
            return False
        existing = self.data.get("recent_files", [])
        if not isinstance(existing, list):
            existing = []
        kept = [
            item
            for item in existing
            if isinstance(item, dict)
            and isinstance(item.get("path"), str)
            and item["path"] != str(target)
        ]
        record: dict[str, Any] = {"path": str(target)}
        if isinstance(name, str) and name.strip():
            record["name"] = name.strip()
        if file_id is not None:
            try:
                fid = int(file_id)
            except (TypeError, ValueError):
                fid = 0
            if fid > 0:
                record["file_id"] = fid
        updated = [record] + kept[: RECENT_FILES_LIMIT - 1]
        if updated == existing:
            return False
        self.data["recent_files"] = updated
        return True

    def recent_files(self) -> list[dict[str, Any]]:
        records = self.data.get("recent_files", [])
        if not isinstance(records, list):
            return []
        return [dict(item) for item in records if isinstance(item, dict)]

    def remove_recent_file(self, path: Path | str) -> bool:
        """Remove one path from the recent list.

        Returns True when a record was removed.  The path is compared in the
        same resolved form used by ``_validate`` so a row rendered from the
        config always matches its stored record.
        """
        target = str(Path(path).expanduser().resolve(strict=False))
        records = self.data.get("recent_files", [])
        if not isinstance(records, list):
            records = []
        kept = [
            item
            for item in records
            if not (isinstance(item, dict) and item.get("path") == target)
        ]
        if len(kept) == len(records):
            return False
        self.data["recent_files"] = kept
        return True

    def clear_recent_files(self) -> int:
        """Drop every recent record, including rows for missing files."""
        records = self.data.get("recent_files", [])
        count = len(records) if isinstance(records, list) else 0
        self.data["recent_files"] = []
        return count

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

    @property
    def history_max_versions(self) -> int:
        return int(self.data["history"]["max_versions"])

    @history_max_versions.setter
    def history_max_versions(self, value: int) -> None:
        self.data["history"]["max_versions"] = _clamp_int(
            value,
            HISTORY_VERSIONS_MIN,
            HISTORY_VERSIONS_MAX,
            HISTORY_VERSIONS_DEFAULT,
        )

    @property
    def history_max_days(self) -> int:
        return int(self.data["history"]["max_days"])

    @history_max_days.setter
    def history_max_days(self, value: int) -> None:
        self.data["history"]["max_days"] = _clamp_int(
            value,
            HISTORY_DAYS_MIN,
            HISTORY_DAYS_MAX,
            HISTORY_DAYS_DEFAULT,
        )

    @property
    def multae_history_versions(self) -> int:
        return int(self.data["multae"]["history_versions"])

    @multae_history_versions.setter
    def multae_history_versions(self, value: int) -> None:
        self.data["multae"]["history_versions"] = _clamp_int(
            value,
            MULTAE_HISTORY_VERSIONS_MIN,
            MULTAE_HISTORY_VERSIONS_MAX,
            MULTAE_HISTORY_VERSIONS_DEFAULT,
        )

    @property
    def multae_history_days(self) -> int:
        return int(self.data["multae"]["history_days"])

    @multae_history_days.setter
    def multae_history_days(self, value: int) -> None:
        self.data["multae"]["history_days"] = _clamp_int(
            value,
            MULTAE_HISTORY_DAYS_MIN,
            MULTAE_HISTORY_DAYS_MAX,
            MULTAE_HISTORY_DAYS_DEFAULT,
        )

    @property
    def vim_mode(self) -> bool:
        return bool(self.data["editor"]["vim_mode"])

    @vim_mode.setter
    def vim_mode(self, value: bool) -> None:
        self.data["editor"]["vim_mode"] = bool(value)

    @property
    def vim_clipboard(self) -> bool:
        return bool(self.data["editor"].get("vim_clipboard", False))

    @vim_clipboard.setter
    def vim_clipboard(self, value: bool) -> None:
        self.data["editor"]["vim_clipboard"] = bool(value)

    @property
    def new_file_format(self) -> str:
        return str(self.data["editor"].get("new_file_format", NEW_FILE_FORMAT_DEFAULT))

    @new_file_format.setter
    def new_file_format(self, value: str) -> None:
        raw = str(value).strip().lower().lstrip(".")
        self.data["editor"]["new_file_format"] = (
            raw if _EXT_RE.fullmatch(raw) else NEW_FILE_FORMAT_DEFAULT
        )

    @property
    def mask_default_enabled(self) -> bool:
        return bool(self.data["editor"].get("mask_default_enabled", False))

    @mask_default_enabled.setter
    def mask_default_enabled(self, value: bool) -> None:
        self.data["editor"]["mask_default_enabled"] = bool(value)

    @property
    def mask_color(self) -> str:
        return str(self.data["editor"].get("mask_color", MASK_COLOR_DEFAULT))

    @mask_color.setter
    def mask_color(self, value: str) -> None:
        raw = str(value).strip().lower()
        self.data["editor"]["mask_color"] = (
            raw if _HEX_COLOR_RE.fullmatch(raw) else MASK_COLOR_DEFAULT
        )

    @property
    def mask_mode(self) -> str:
        return normalize_mask_mode(self.data["editor"].get("mask_mode"))

    @mask_mode.setter
    def mask_mode(self, value: str) -> None:
        self.data["editor"]["mask_mode"] = normalize_mask_mode(value)

    @property
    def mask_window(self) -> int:
        return normalize_mask_window(self.data["editor"].get("mask_window"))

    @mask_window.setter
    def mask_window(self, value: int) -> None:
        self.data["editor"]["mask_window"] = normalize_mask_window(value)

    @property
    def quick_input_enabled(self) -> bool:
        return bool(self.data["editor"].get("quick_input_enabled", True))

    @quick_input_enabled.setter
    def quick_input_enabled(self, value: bool) -> None:
        self.data["editor"]["quick_input_enabled"] = bool(value)

    @property
    def quick_input_key(self) -> str:
        return normalize_quick_input_key(
            self.data["editor"].get("quick_input_key", QUICK_INPUT_DEFAULT_KEY)
        )

    @quick_input_key.setter
    def quick_input_key(self, value: str) -> None:
        self.data["editor"]["quick_input_key"] = normalize_quick_input_key(value)

    @property
    def quick_input_items(self) -> list[dict[str, str]]:
        return normalize_quick_input_items(
            self.data["editor"].get("quick_input_items", [])
        )

    @quick_input_items.setter
    def quick_input_items(self, value: list[dict[str, str]]) -> None:
        self.data["editor"]["quick_input_items"] = normalize_quick_input_items(value)

    @property
    def auto_pair_enabled(self) -> bool:
        return bool(self.data["editor"].get("auto_pair_enabled", True))

    @auto_pair_enabled.setter
    def auto_pair_enabled(self, value: bool) -> None:
        self.data["editor"]["auto_pair_enabled"] = bool(value)

    @property
    def font_size(self) -> int:
        return int(self.data.get("ui", {}).get("font_size", FONT_SIZE_DEFAULT))

    @font_size.setter
    def font_size(self, value: int) -> None:
        self.data.setdefault("ui", {})["font_size"] = _clamp_int(
            value, FONT_SIZE_MIN, FONT_SIZE_MAX, FONT_SIZE_DEFAULT
        )

    @property
    def theme(self) -> str:
        """界面主题：system、light 或 dark。"""
        return normalize_theme_mode(self.data.get("ui", {}).get("theme"))

    @theme.setter
    def theme(self, value: str) -> None:
        self.data.setdefault("ui", {})["theme"] = normalize_theme_mode(value)

    # -- opener -------------------------------------------------------
    def opener_keys(self) -> list[str]:
        """返回按界面顺序排列的 MIME 组；允许没有 opener 的空组。"""
        keys: list[str] = []
        for raw in self.data.get("opener_groups", []):
            if not isinstance(raw, str):
                continue
            try:
                key = normalize_opener_key(raw)
            except ValueError:
                continue
            if key not in keys:
                keys.append(key)
        for item in self.data["openers"]:
            if item["mime"] not in keys:
                keys.append(item["mime"])
        return keys

    def _flatten_openers(self) -> None:
        keys = self.opener_keys()
        grouped: dict[str, list[dict[str, str]]] = {key: [] for key in keys}
        for item in self.data["openers"]:
            grouped.setdefault(item["mime"], []).append(item)
        self.data["opener_groups"] = keys
        self.data["openers"] = [entry for key in keys for entry in grouped.get(key, [])]

    def add_opener_group(self, mime: str) -> str:
        key = normalize_opener_key(mime)
        groups = self.data.setdefault("opener_groups", [])
        if key not in groups:
            groups.append(key)
        self._flatten_openers()
        return key

    def openers_in_group(self, mime: str) -> list[tuple[int, dict[str, str]]]:
        key = normalize_opener_key(mime)
        return [
            (index, item)
            for index, item in enumerate(self.data["openers"])
            if item["mime"] == key
        ]

    def reorder_opener_group(self, mime: str, ordered_indices: list[int]) -> bool:
        key = normalize_opener_key(mime)
        items = self.data["openers"]
        positions = [
            index for index, item in enumerate(items) if item["mime"] == key
        ]
        if len(positions) != len(ordered_indices):
            return False
        if sorted(ordered_indices) != sorted(positions):
            return False
        chosen = [items[index] for index in ordered_indices]
        for position, entry in zip(positions, chosen):
            items[position] = entry
        self._flatten_openers()
        return True

    def openers_for(
        self, mime: str | None, suffix: str | None = None
    ) -> list[dict[str, str]]:
        """返回所有匹配的候选，严格按配置列表顺序即优先级。"""
        wanted = (mime or "").strip().lower()
        ext = (suffix or "").strip().lower().lstrip(".")
        type_wide = wanted.split("/", 1)[0] + "/*" if "/" in wanted else None
        matches: list[dict[str, str]] = []
        for item in self.data["openers"]:
            key = item["mime"]
            if (
                (wanted and key == wanted)
                or (ext and "/" not in key and key == ext)
                or (type_wide and key == type_wide)
                or key == "*"
            ):
                matches.append(item)
        return matches

    def quick_opener_for(
        self, mime: str | None, suffix: str | None = None
    ) -> dict[str, str] | None:
        """Return the first configured built-in quick opener for a file."""
        wanted = (mime or "").strip().lower()
        ext = (suffix or "").strip().lower().lstrip(".")
        type_wide = wanted.split("/", 1)[0] + "/*" if "/" in wanted else None
        for item in self.data.get("quick_openers", []):
            key = item.get("mime", "")
            if (
                (wanted and key == wanted)
                or (ext and "/" not in key and key == ext)
                or (type_wide and key == type_wide)
                or key == "*"
            ):
                return item
        return None

    def opener_for(
        self, mime: str | None, suffix: str | None = None
    ) -> dict[str, str] | None:
        """返回优先级最高的 opener；None 表示交给系统。"""
        entries = self.openers_for(mime, suffix)
        return entries[0] if entries else None

    def add_opener(
        self,
        mime: str,
        command: str | None,
        label: str | None = None,
        app_id: str | None = None,
        front: bool = False,
    ) -> int:
        key = normalize_opener_key(mime)
        self.add_opener_group(key)
        entry: dict[str, str] = {"mime": key, "command": command}
        if label:
            entry["label"] = label
        if app_id:
            entry["app_id"] = app_id
        if app_id:
            self.data["openers"] = [
                x for x in self.data["openers"]
                if not (x["mime"] == key and x.get("app_id") == app_id)
            ]
        if front:
            index = next(
                (
                    i
                    for i, item in enumerate(self.data["openers"])
                    if item["mime"] == key
                ),
                len(self.data["openers"]),
            )
            self.data["openers"].insert(index, entry)
        else:
            self.data["openers"].append(entry)
        self._flatten_openers()
        index = self.data["openers"].index(entry)
        return index

    def update_opener(
        self,
        index: int,
        mime: str,
        command: str | None,
        label: str | None = None,
        app_id: str | None = None,
    ) -> None:
        key = normalize_opener_key(mime)
        if not 0 <= index < len(self.data["openers"]):
            raise IndexError("opener 索引无效")
        entry: dict[str, str] = {"mime": key, "command": command}
        if label:
            entry["label"] = label
        if app_id:
            entry["app_id"] = app_id
        self.data["openers"][index] = entry
        self._flatten_openers()

    def remove_opener_at(self, index: int) -> bool:
        if not 0 <= index < len(self.data["openers"]):
            return False
        del self.data["openers"][index]
        self._flatten_openers()
        return True

    def move_opener(self, index: int, delta: int) -> bool:
        target = index + delta
        if not (0 <= index < len(self.data["openers"])) or not (
            0 <= target < len(self.data["openers"])
        ):
            return False
        items = self.data["openers"]
        items[index], items[target] = items[target], items[index]
        self._flatten_openers()
        return True

    def set_opener(
        self,
        mime: str,
        command: str | None,
        label: str | None = None,
        app_id: str | None = None,
    ) -> None:
        """兼容旧调用：替换该键的全部条目。"""
        key = normalize_opener_key(mime)
        self.data["openers"] = [x for x in self.data["openers"] if x["mime"] != key]
        self.add_opener(key, command, label=label, app_id=app_id)

    def remove_opener(self, mime: str) -> bool:
        try:
            key = normalize_opener_key(mime)
        except ValueError:
            return False
        before = len(self.data["openers"])
        self.data["openers"] = [x for x in self.data["openers"] if x["mime"] != key]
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

    # -- 图目录根 -----------------------------------------------------
    def add_graph_root(self, tag_id: int) -> bool:
        roots = self.data.setdefault("graph_roots", [])
        value = int(tag_id)
        if value in roots:
            return False
        roots.append(value)
        return True

    def remove_graph_root(self, tag_id: int) -> bool:
        roots = self.data["graph_roots"]
        value = int(tag_id)
        if value in roots:
            roots.remove(value)
            return True
        return False

    @property
    def graph_highlight_colors(self) -> list[str]:
        graph = self.data.get("graph", {})
        colors = graph.get("highlight_colors", []) if isinstance(graph, dict) else []
        return [str(item) for item in colors if isinstance(item, str) and item.strip()]

    @graph_highlight_colors.setter
    def graph_highlight_colors(self, values: list[str]) -> None:
        graph = self.data.setdefault("graph", {})
        if not isinstance(graph, dict):
            graph = {}
            self.data["graph"] = graph
        graph["highlight_colors"] = [str(item).strip() for item in values if str(item).strip()]
