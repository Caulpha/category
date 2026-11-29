"""Small per-inspired todo model.

The page keeps its own JSON file; it never writes to the Category database.
Items use per's idea of an action plus a time coordinate, but intentionally
omit per's drag grid, progress targets, parent plans and diary.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

KINDS = ("soon", "day", "week", "month", "year", "none")
KIND_LABELS = {
    "soon": "近期",
    "day": "某天",
    "week": "某周",
    "month": "某月",
    "year": "某年",
    "none": "无期限",
}
DATED_KINDS = ("day", "week", "month", "year")
STATES = ("open", "done", "pending", "dropped")
STATE_LABELS = {
    "open": "待办",
    "done": "已完成",
    "pending": "搁置",
    "dropped": "已放弃",
}
FILTERS = ("open", "soon", "week", "month", "none", "done", "pending", "dropped")
FILTER_LABELS = {
    "open": "全部待办",
    "soon": "近期待排",
    "week": "本周",
    "month": "本月",
    "none": "无期限",
    "done": "已完成",
    "pending": "搁置",
    "dropped": "已放弃",
}

_WEEK_RE = re.compile(r"^(\d{4})-W(\d{1,2})$")
_MONTH_RE = re.compile(r"^(\d{4})-(\d{1,2})$")
_YEAR_RE = re.compile(r"^(\d{4})$")


class TodoError(ValueError):
    """A user-actionable validation or storage error."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def current_week(day: date | None = None) -> str:
    value = (day or date.today()).isocalendar()
    return f"{value.year}-W{value.week:02d}"


def current_month(day: date | None = None) -> str:
    return (day or date.today()).strftime("%Y-%m")


def current_year(day: date | None = None) -> str:
    return (day or date.today()).strftime("%Y")


def default_value(kind: str, day: date | None = None) -> str:
    if kind == "day":
        return (day or date.today()).isoformat()
    if kind == "week":
        return current_week(day)
    if kind == "month":
        return current_month(day)
    if kind == "year":
        return current_year(day)
    return ""


def normalize_value(kind: str, value: str) -> str:
    """Validate and canonicalise the time coordinate for a kind."""
    if kind not in KINDS:
        raise TodoError(f"未知的时间粒度：{kind}")
    text = (value or "").strip()
    if kind in ("soon", "none"):
        return ""
    if not text:
        raise TodoError(f"{KIND_LABELS[kind]}需要填写时间")
    if kind == "day":
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError as exc:
            raise TodoError("某天要写成 2026-11-29") from exc
    if kind == "week":
        match = _WEEK_RE.fullmatch(text)
        if not match:
            raise TodoError("某周要写成 2026-W48")
        year, week = int(match.group(1)), int(match.group(2))
        try:
            date.fromisocalendar(year, week, 1)
        except ValueError as exc:
            raise TodoError(f"{year} 年没有第 {week} 周") from exc
        return f"{year}-W{week:02d}"
    if kind == "month":
        match = _MONTH_RE.fullmatch(text)
        if not match:
            raise TodoError("某月要写成 2026-11")
        year, month = int(match.group(1)), int(match.group(2))
        if not 1 <= month <= 12:
            raise TodoError(f"{year} 年没有第 {month} 月")
        return f"{year}-{month:02d}"
    match = _YEAR_RE.fullmatch(text)
    if not match:
        raise TodoError("某年要写成 2026")
    return match.group(0)


def waiting_days(created: str) -> int:
    try:
        then = datetime.fromisoformat(created).astimezone().date()
    except (TypeError, ValueError):
        return 0
    return max(0, (date.today() - then).days)


def describe(item: dict) -> str:
    kind = item["kind"]
    state = item.get("state", "open")
    suffix = "" if state == "open" else f" · {STATE_LABELS.get(state, state)}"
    if kind == "soon":
        days = waiting_days(item.get("created", ""))
        return "近期" + (f" · 等了 {days} 天" if days else "") + suffix
    if kind == "none":
        return "无期限" + suffix
    return f"{KIND_LABELS.get(kind, kind)} · {item.get('value', '')}{suffix}"


def data_path() -> Path:
    override = os.environ.get("SIMPLE_TODO_DATA")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "share"
    return root / "category" / "plugins" / "simple_todo" / "tasks.json"


def _clean_item(raw: object) -> dict | None:
    if not isinstance(raw, dict):
        return None
    text = str(raw.get("text", "")).strip()
    kind = str(raw.get("kind", ""))
    state = str(raw.get("state", "open"))
    if not text or kind not in KINDS or state not in STATES:
        return None
    try:
        value = normalize_value(kind, str(raw.get("value", "")))
    except TodoError:
        return None
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex),
        "text": text,
        "kind": kind,
        "value": value,
        "state": state,
        "created": str(raw.get("created") or _now_iso()),
        "done_at": str(raw.get("done_at") or ""),
    }


class TodoStore:
    """JSON-backed task store with a small undo stack."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path).expanduser() if path else data_path()
        self.items: list[dict] = []
        self.error = ""
        self._undo: list[tuple[str, list[dict]]] = []
        self.load()

    @property
    def undo_label(self) -> str:
        return self._undo[-1][0] if self._undo else ""

    def load(self) -> None:
        self.items = []
        self.error = ""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, json.JSONDecodeError) as exc:
            self.error = f"无法读取任务文件：{exc}"
            return
        if not isinstance(raw, dict) or not isinstance(raw.get("items"), list):
            self.error = "任务文件格式不正确，已从空列表开始"
            return
        skipped = 0
        for entry in raw["items"]:
            item = _clean_item(entry)
            if item is None:
                skipped += 1
            else:
                self.items.append(item)
        if skipped:
            self.error = f"跳过了 {skipped} 条损坏的任务记录"

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(
                prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(
                        {"version": 1, "items": self.items},
                        handle,
                        ensure_ascii=False,
                        indent=2,
                    )
                    handle.write("\n")
                os.replace(temporary, self.path)
            except Exception:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
        except OSError as exc:
            raise TodoError(f"无法保存任务：{exc}") from exc

    def _push_undo(self, label: str) -> None:
        self._undo.append((label, copy.deepcopy(self.items)))
        if len(self._undo) > 50:
            self._undo.pop(0)

    def _rollback_due_to_failure(self) -> None:
        if self._undo:
            self.items = self._undo.pop()[1]

    def add(self, text: str, kind: str, value: str = "") -> dict:
        text = (text or "").strip()
        if not text:
            raise TodoError("任务内容不能为空")
        if len(text) > 500:
            raise TodoError("任务内容太长（最多 500 字）")
        kind = kind if kind in KINDS else "none"
        normalized = normalize_value(kind, value)
        item = {
            "id": uuid.uuid4().hex,
            "text": text,
            "kind": kind,
            "value": normalized,
            "state": "open",
            "created": _now_iso(),
            "done_at": "",
        }
        self._push_undo(f"添加「{text}」")
        try:
            self.items.append(item)
            self.save()
        except Exception:
            self._rollback_due_to_failure()
            raise
        return item

    def update(self, item_id: str, *, text: str, kind: str, value: str) -> dict:
        item = self.get(item_id)
        if item is None:
            raise TodoError("找不到这条任务")
        text = (text or "").strip()
        if not text:
            raise TodoError("任务内容不能为空")
        if len(text) > 500:
            raise TodoError("任务内容太长（最多 500 字）")
        if kind not in KINDS:
            raise TodoError("未知的时间粒度")
        normalized = normalize_value(kind, value)
        old = copy.deepcopy(item)
        self._push_undo(f"编辑「{old['text']}」")
        try:
            item.update(
                text=text,
                kind=kind,
                value=normalized,
            )
            self.save()
        except Exception:
            item.clear()
            item.update(old)
            self._rollback_due_to_failure()
            raise
        return item

    def set_state(self, item_id: str, state: str) -> dict:
        if state not in STATES:
            raise TodoError(f"未知状态：{state}")
        item = self.get(item_id)
        if item is None:
            raise TodoError("找不到这条任务")
        if item["state"] == state:
            return item
        labels = {"open": "恢复", "done": "完成", "pending": "暂缓", "dropped": "放弃"}
        self._push_undo(f"{labels[state]}「{item['text']}」")
        old = copy.deepcopy(item)
        try:
            item["state"] = state
            if state in ("done", "dropped"):
                item["done_at"] = _now_iso()
            else:
                item["done_at"] = ""
            self.save()
        except Exception:
            item.clear()
            item.update(old)
            self._rollback_due_to_failure()
            raise
        return item

    def delete(self, item_id: str) -> str:
        item = self.get(item_id)
        if item is None:
            raise TodoError("找不到这条任务")
        text = item["text"]
        self._push_undo(f"删除「{text}」")
        try:
            self.items = [entry for entry in self.items if entry["id"] != item_id]
            self.save()
        except Exception:
            self._rollback_due_to_failure()
            raise
        return text

    def undo(self) -> str:
        if not self._undo:
            raise TodoError("没有可撤销的操作")
        label, snapshot = self._undo.pop()
        current = copy.deepcopy(self.items)
        self.items = snapshot
        try:
            self.save()
        except Exception:
            self.items = current
            self._undo.append((label, snapshot))
            raise
        return label

    def get(self, item_id: str) -> dict | None:
        return next((item for item in self.items if item["id"] == item_id), None)

    def counts(self) -> dict[str, int]:
        open_items = [item for item in self.items if item["state"] == "open"]
        week = current_week()
        month = current_month()
        return {
            "open": len(open_items),
            "soon": sum(1 for item in open_items if item["kind"] == "soon"),
            "week": sum(
                1
                for item in open_items
                if item["kind"] == "week" and item["value"] == week
            ),
            "month": sum(
                1
                for item in open_items
                if item["kind"] == "month" and item["value"] == month
            ),
            "done": sum(1 for item in self.items if item["state"] == "done"),
            "pending": sum(1 for item in self.items if item["state"] == "pending"),
        }

    def visible(self, filter_key: str) -> list[dict]:
        if filter_key not in FILTERS:
            filter_key = "open"
        week = current_week()
        month = current_month()
        if filter_key == "done":
            selected = [item for item in self.items if item["state"] == "done"]
            return sorted(selected, key=lambda item: item.get("done_at", ""), reverse=True)
        if filter_key == "dropped":
            selected = [item for item in self.items if item["state"] == "dropped"]
            return sorted(selected, key=lambda item: item.get("done_at", ""), reverse=True)
        if filter_key == "pending":
            selected = [item for item in self.items if item["state"] == "pending"]
            return sorted(selected, key=lambda item: item.get("created", ""))
        selected = [item for item in self.items if item["state"] == "open"]
        if filter_key == "soon":
            selected = [item for item in selected if item["kind"] == "soon"]
        elif filter_key == "week":
            selected = [
                item
                for item in selected
                if item["kind"] == "week" and item["value"] == week
            ]
        elif filter_key == "month":
            selected = [
                item
                for item in selected
                if item["kind"] == "month" and item["value"] == month
            ]
        elif filter_key == "none":
            selected = [item for item in selected if item["kind"] == "none"]
        order = {kind: index for index, kind in enumerate(KINDS)}
        return sorted(
            selected,
            key=lambda item: (
                order.get(item["kind"], 99),
                item.get("value", ""),
                item.get("created", ""),
            ),
        )


__all__ = [
    "DATED_KINDS",
    "FILTERS",
    "FILTER_LABELS",
    "KINDS",
    "KIND_LABELS",
    "STATE_LABELS",
    "STATES",
    "TodoError",
    "TodoStore",
    "current_month",
    "current_week",
    "current_year",
    "data_path",
    "default_value",
    "describe",
    "normalize_value",
    "waiting_days",
]
