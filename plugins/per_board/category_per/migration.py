"""First-run data import for the full per plugin.

The plugin owns its copy of per's ``data.json``.  On the first page build it
seeds that copy from the adjacent standalone per project (when present) and
merges the old Simple Todo tasks.  The source files are read-only: both the
original per data and the old tasks.json stay untouched.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SIMPLE_KINDS = {"soon", "day", "week", "month", "year", "none"}
SIMPLE_STATES = {"open", "done", "pending", "dropped"}

DEFAULT_AVAILABILITY = {"weekly": {}, "overrides": {}}


class MigrationError(RuntimeError):
    """Existing plugin data could not be read safely."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def plugin_data_home() -> Path:
    """Directory containing this plugin's per data and diary."""
    override = os.environ.get("CATEGORY_PER_HOME")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "category" / "plugins" / "per"


def simple_todo_path() -> Path:
    override = os.environ.get("SIMPLE_TODO_DATA")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "category" / "plugins" / "simple_todo" / "tasks.json"


def _blank_data() -> dict[str, Any]:
    return {"version": 1, "availability": copy.deepcopy(DEFAULT_AVAILABILITY), "items": []}


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _valid_per_data(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict) or value.get("version") != 1:
        return None
    if not isinstance(value.get("items"), list):
        return None
    return value


def _legacy_candidates() -> list[Path]:
    candidates: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        resolved = path.expanduser()
        if resolved not in seen:
            seen.add(resolved)
            candidates.append(resolved)

    explicit = os.environ.get("CATEGORY_PER_IMPORT")
    if explicit:
        path = Path(explicit).expanduser()
        add(path / "data.json" if path.is_dir() else path)

    per_home = os.environ.get("PER_HOME")
    if per_home:
        add(Path(per_home).expanduser() / "data.json")

    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    add(root / "per" / "data.json")

    # In the source checkout Category sits next to per under the same parent
    # (caulpha/category and caulpha/per).  Installing the plugin elsewhere
    # simply means this candidate does not exist.
    package = Path(__file__).resolve().parent
    ancestors = [package, *list(package.parents)[:8]]
    for ancestor in ancestors:
        add(ancestor / "per" / "data.json")

    return [path for path in candidates if path.is_file()]


def _find_legacy_per() -> tuple[Path, dict[str, Any]] | None:
    for path in _legacy_candidates():
        try:
            data = _valid_per_data(_read_json(path))
        except (OSError, json.JSONDecodeError):
            continue
        if data is not None:
            return path, data
    return None


def _simple_items(path: Path) -> list[Any] | None:
    if not path.is_file():
        return None
    try:
        value = _read_json(path)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("items"), list):
        return None
    return value["items"]


def _copy_diary(source: Path, target: Path) -> int:
    if not source.is_dir():
        return 0
    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    for path in sorted(source.glob("*.md")):
        destination = target / path.name
        if destination.exists():
            continue
        try:
            shutil.copy2(path, destination)
            copied += 1
        except OSError:
            continue
    return copied


def _per_item(raw: dict[str, Any], item_id: str) -> dict[str, Any] | None:
    text = str(raw.get("text", "")).strip()
    kind = str(raw.get("kind", ""))
    state = str(raw.get("state", "open"))
    if not text or kind not in SIMPLE_KINDS or state not in SIMPLE_STATES:
        return None
    value = str(raw.get("value", "") or "")
    item: dict[str, Any] = {
        "id": item_id,
        "action": text,
        "kind": kind,
        "value": value,
        "part": "",
        "parent": "",
        "state": state,
        "created": str(raw.get("created") or _now_iso()),
        "target": None,
        "unit": "",
        "quota": 0,
        "ptype": "none",
        "ref": "",
        "date": "",
        "week": "",
        "inc": 0,
    }
    done_at = str(raw.get("done_at") or "").strip()
    if done_at:
        item["done_at"] = done_at
    return item


def _merge_simple(target: dict[str, Any], raw_items: list[Any]) -> tuple[int, int]:
    items = target["items"]
    seen_ids: set[str] = set()
    for item in items:
        if isinstance(item, dict) and item.get("id") is not None:
            seen_ids.add(str(item["id"]))
    imported = 0
    skipped = 0
    for raw in raw_items:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        item_id = str(raw.get("id") or uuid.uuid4().hex)
        if item_id in seen_ids:
            # Keep every task even if an id collides with an item already in
            # per's data; per identifies items by id.
            item_id = uuid.uuid4().hex
        converted = _per_item(raw, item_id)
        if converted is None:
            skipped += 1
            continue
        items.append(converted)
        seen_ids.add(item_id)
        imported += 1
    return imported, skipped


def migrate_once(home: str | Path | None = None) -> dict[str, Any]:
    """Seed/merge the plugin's data once.

    Returns a small report (source paths and item counts).  A marker in the
    data directory prevents a second import when pages are reopened.
    """
    home_path = Path(home).expanduser() if home else plugin_data_home()
    home_path.mkdir(parents=True, exist_ok=True)
    data_path = home_path / "data.json"
    marker_path = home_path / "imports.json"

    if marker_path.is_file():
        return {"skipped": True}

    seeded_from: Path | None = None
    diary_copied = 0
    target: dict[str, Any] | None

    if data_path.exists():
        try:
            raw_target = _read_json(data_path)
        except (OSError, json.JSONDecodeError) as exc:
            raise MigrationError(f"无法读取 per 数据：{exc}") from exc
        target = _valid_per_data(raw_target)
        if target is None:
            raise MigrationError("per 数据文件格式不正确，拒绝覆盖")
    else:
        found = _find_legacy_per()
        target = None
        if found is not None:
            seeded_from, source_data = found
            # Never seed a separate plugin with the very file it owns.
            if seeded_from.resolve() != data_path.resolve():
                target = copy.deepcopy(source_data)
                diary_copied = _copy_diary(
                    seeded_from.parent / "diary", home_path / "diary"
                )

    if target is None:
        target = _blank_data()

    changed = False
    if not isinstance(target.get("availability"), dict):
        target["availability"] = copy.deepcopy(DEFAULT_AVAILABILITY)
        changed = True
    for key in ("weekly", "overrides"):
        if not isinstance(target["availability"].get(key), dict):
            target["availability"][key] = {}
            changed = True

    simple_path = simple_todo_path()
    simple_items = _simple_items(simple_path)
    imported = 0
    skipped = 0
    if simple_items is not None:
        imported, skipped = _merge_simple(target, simple_items)
        changed = changed or imported > 0

    if seeded_from is not None or imported > 0 or changed or (simple_items is not None and not data_path.exists()):
        _write_json(data_path, target)
        write_data = True
    else:
        write_data = False

    marker_written = False
    if seeded_from is not None or simple_items is not None:
        report = {
            "seeded_from": str(seeded_from) if seeded_from else "",
            "diary_copied": diary_copied,
            "simple_todo": str(simple_path) if simple_items is not None else "",
            "simple_imported": imported,
            "simple_skipped": skipped,
            "imported_at": _now_iso(),
        }
        _write_json(marker_path, report)
        marker_written = True

    return {
        "skipped": False,
        "seeded_from": str(seeded_from) if seeded_from else "",
        "diary_copied": diary_copied,
        "simple_imported": imported,
        "simple_skipped": skipped,
        "data_written": write_data,
        "marker_written": marker_written,
    }
