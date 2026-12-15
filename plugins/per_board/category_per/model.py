"""Pure data model and operations for the native per planner.

The original per project kept this logic in ``index.html``.  Keeping it here,
free of GTK, makes the board rules testable and lets the page reuse the exact
same time-coordinate semantics.
"""

from __future__ import annotations

import copy
import math
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any

KIND_LABEL = {
    "block": "某天某段",
    "day": "某天",
    "week": "某周",
    "month": "某月",
    "year": "某年",
    "none": "无期限",
    "soon": "近期",
    "prog": "进度目标",
    "occ": "实例",
}
PART_LABEL = {"am": "上午", "pm": "下午", "ev": "晚上"}
STATE_LABEL = {"open": "未完成", "done": "已完成", "pending": "搁置", "dropped": "已放弃"}
WD = ("一", "二", "三", "四", "五", "六", "日")

DEFAULT_AVAILABILITY = {"weekly": {}, "overrides": {}}
DEFAULT_ITEM: dict[str, Any] = {
    "id": "",
    "action": "",
    "kind": "none",
    "value": "",
    "part": "",
    "parent": "",
    "state": "open",
    "created": "",
    "target": None,
    "unit": "",
    "quota": 0,
    "ptype": "none",
    "ref": "",
    "date": "",
    "week": "",
    "inc": 0,
}
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_YEAR_RE = re.compile(r"^\d{4}$")
_WEEK_RE = re.compile(r"^(\d{4})-[Ww](\d{1,2})$")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def blank_data() -> dict[str, Any]:
    return {"version": 1, "availability": copy.deepcopy(DEFAULT_AVAILABILITY), "items": []}


def normalize_data(value: Any) -> dict[str, Any]:
    """Return a complete, independent copy of a per database."""
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("items"), list):
        raise ValueError("per 数据格式不正确：需要 version 1 与 items 列表")
    data = copy.deepcopy(value)
    availability = data.get("availability")
    if not isinstance(availability, dict):
        availability = copy.deepcopy(DEFAULT_AVAILABILITY)
        data["availability"] = availability
    for key in ("weekly", "overrides"):
        if not isinstance(availability.get(key), dict):
            availability[key] = {}
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for raw in data["items"]:
        if not isinstance(raw, dict):
            continue
        item = copy.deepcopy(raw)
        for key, default in DEFAULT_ITEM.items():
            if key not in item:
                item[key] = copy.deepcopy(default)
        item_id = str(item.get("id") or "")
        while not item_id or item_id in seen:
            item_id = uuid.uuid4().hex
        item["id"] = item_id
        seen.add(item_id)
        item["action"] = str(item.get("action") or "")
        item["state"] = str(item.get("state") or "open")
        if not item.get("created"):
            item["created"] = now_iso()
        items.append(item)
    data["items"] = items
    return data


# ---------------------------------------------------------------------------
# Dates.  Per deliberately works in the user's local calendar, never UTC days.
# ---------------------------------------------------------------------------


def parse_dt(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed


def local_dt(value: str) -> datetime | None:
    parsed = parse_dt(value)
    return parsed.astimezone() if parsed is not None else None


def today_str() -> str:
    return date.today().isoformat()


def parse_date(value: str) -> date:
    if not _DATE_RE.match(str(value or "")):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    return date.fromisoformat(value)


def fmt_date(value: date) -> str:
    return value.isoformat()


def add_days(value: str, days: int) -> str:
    return fmt_date(parse_date(value) + timedelta(days=days))


def dow_of(value: str) -> int:
    return parse_date(value).weekday()


def week_start_of(value: str) -> str:
    return add_days(value, -dow_of(value))


def iso_week(value: str) -> str:
    year, week, _ = parse_date(value).isocalendar()
    return f"{year}-W{week:02d}"


def norm_week(value: str) -> str | None:
    match = _WEEK_RE.match(str(value or "").strip())
    if not match:
        return None
    year, week = int(match.group(1)), int(match.group(2))
    try:
        date.fromisocalendar(year, week, 1)
    except ValueError:
        return None
    return f"{year}-W{week:02d}"


def shift_week(value: str, direction: int) -> str:
    match = _WEEK_RE.match(str(value or ""))
    if not match:
        return value
    try:
        monday = date.fromisocalendar(int(match.group(1)), int(match.group(2)), 1)
    except ValueError:
        return value
    return iso_week(fmt_date(monday + timedelta(days=7 * direction)))


def month_of(value: str) -> str:
    return str(value or "")[:7]


def year_of(value: str) -> str:
    return str(value or "")[:4]


def shift_month(value: str, direction: int) -> str:
    match = re.match(r"^(\d{4})-(\d{2})", str(value or ""))
    if not match:
        return value
    year, month = int(match.group(1)), int(match.group(2))
    index = year * 12 + (month - 1) + direction
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def shift_year(value: str, direction: int) -> str:
    try:
        return f"{int(value) + direction:04d}"
    except (TypeError, ValueError):
        return value


def time_within(parent: dict[str, Any] | None, value: str) -> bool:
    if not parent or not parent.get("value") or not value:
        return True
    if parent.get("kind") not in ("year", "month", "week"):
        return True
    return str(value).startswith(str(parent["value"]))


def days_waiting(value: str, now: datetime | None = None) -> int:
    parsed = parse_dt(value)
    if parsed is None:
        return 0
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.astimezone()
    return max(0, math.floor((current - parsed).total_seconds() / 86400))


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


class Model:
    """A mutable per database plus its undo stack.

    ``undo_stack`` is deliberately kept outside the persisted data, matching
    per's in-memory undo history.  UI selection also stays in the page.
    """

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data = normalize_data(data) if data is not None else blank_data()
        self.undo_stack: list[dict[str, str]] = []

    @property
    def items(self) -> list[dict[str, Any]]:
        return self.data["items"]

    def by_id(self, item_id: str | None) -> dict[str, Any] | None:
        if not item_id:
            return None
        for item in self.items:
            if item.get("id") == item_id:
                return item
        return None

    def snapshot(self, label: str) -> None:
        self.undo_stack.append({"label": label, "data": copy.deepcopy(self.data)})
        if len(self.undo_stack) > 50:
            self.undo_stack.pop(0)

    def undo(self) -> str | None:
        if not self.undo_stack:
            return None
        record = self.undo_stack.pop()
        self.data = record["data"]
        return record["label"]

    def _new_item(self, fields: dict[str, Any]) -> dict[str, Any]:
        item = copy.deepcopy(DEFAULT_ITEM)
        item["id"] = uuid.uuid4().hex
        item["created"] = now_iso()
        item.update(fields)
        item["id"] = str(item.get("id") or uuid.uuid4().hex)
        return item

    def validate_item_fields(
        self,
        *,
        action: str,
        kind: str,
        value: str = "",
        part: str = "",
        parent_id: str = "",
        target: Any = None,
        ptype: str = "none",
        exclude_id: str | None = None,
    ) -> tuple[dict[str, Any], str]:
        """Validate a new/edited item and return the normalized fields.

        Raises ``ValueError`` with a user-facing message.
        """
        action = str(action or "").strip()
        if not action:
            raise ValueError("动作不能空")
        if kind not in KIND_LABEL or kind == "occ":
            raise ValueError("粒度不正确")
        parent = self.by_id(parent_id) if parent_id else None
        if parent_id and parent is None:
            raise ValueError("父条目不存在")
        if parent is not None and parent.get("id") == exclude_id:
            raise ValueError("条目不能以自己为父条目")

        if kind == "prog":
            if ptype not in ("none", "week"):
                raise ValueError("进度排期类型不正确")
            if ptype == "week":
                schedule = norm_week(value)
                if not schedule:
                    raise ValueError("排期要写成 2026-W43，或者留空 = 无期限")
                value = schedule
            else:
                value = ""
            target_value: int | None
            if target is None or str(target).strip() == "":
                target_value = None
            else:
                try:
                    target_value = int(target)
                except (TypeError, ValueError) as exc:
                    raise ValueError("目标数要填正整数，或者留空 = 无穷") from exc
                if target_value <= 0:
                    target_value = None
            unit = ""
            quota = 0
            return (
                {
                    "action": action,
                    "kind": "prog",
                    "value": value,
                    "part": "",
                    "parent": parent_id,
                    "ptype": ptype,
                    "target": target_value,
                    "unit": unit,
                    "quota": quota,
                },
                action,
            )

        # Values for ordinary time coordinates.
        part = str(part or "")
        if kind == "block":
            parse_date(value)
            part = part or "am"
            if part not in PART_LABEL:
                raise ValueError("上午/下午/晚上的段不正确")
        elif kind == "day":
            parse_date(value)
            part = ""
        elif kind == "week":
            normalized = norm_week(value)
            if not normalized:
                raise ValueError("周要写成 2026-W43")
            value = normalized
            part = ""
        elif kind == "month":
            if not _MONTH_RE.match(value or ""):
                raise ValueError("月要写成 2026-11")
            part = ""
        elif kind == "year":
            if not _YEAR_RE.match(value or ""):
                raise ValueError("年要写成 2026")
            part = ""
        elif kind in ("none", "soon"):
            value = ""
            part = ""
        if kind in ("block", "day", "week", "month", "year") and not value:
            raise ValueError("这个粒度需要时间值")
        if parent_id and not time_within(parent, value):
            raise ValueError(f"父条目的时间是 {parent.get('value') if parent else ''}，这条不在范围内")
        return (
            {
                "action": action,
                "kind": kind,
                "value": value,
                "part": part,
                "parent": parent_id,
                "ptype": "",
                "target": None,
                "unit": "",
                "quota": 0,
            },
            action,
        )

    def add_item(self, fields: dict[str, Any]) -> dict[str, Any]:
        kind = str(fields.get("kind") or "none")
        if kind == "occ":
            raise ValueError("实例只能由进度目标生成")
        normalized, action = self.validate_item_fields(
            action=str(fields.get("action") or ""),
            kind=kind,
            value=str(fields.get("value") or ""),
            part=str(fields.get("part") or ""),
            parent_id=str(fields.get("parent") or ""),
            target=fields.get("target"),
            ptype=str(fields.get("ptype") or "none"),
            exclude_id=fields.get("id"),
        )
        # Progress-specific extra fields were already handled above.
        if kind == "prog":
            raw_unit = str(fields.get("unit") or "").strip()
            raw_quota = fields.get("quota") or 0
            try:
                quota = max(0, int(raw_quota))
            except (TypeError, ValueError):
                quota = 0
            normalized["unit"] = raw_unit
            normalized["quota"] = quota
        for key in ("ref", "date", "week", "inc"):
            if key in fields:
                normalized[key] = fields[key]
        item = self._new_item(normalized)
        item["action"] = action
        self.snapshot(f"新增「{action}」")
        self.items.append(item)
        return item

    def update_item(self, item_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        item = self.by_id(item_id)
        if item is None:
            raise ValueError("条目不存在")
        if item.get("kind") == "occ":
            raise ValueError("实例不能直接改时间；请拖动或完成它")
        kind = str(fields.get("kind") or item.get("kind") or "none")
        normalized, action = self.validate_item_fields(
            action=str(fields.get("action") or ""),
            kind=kind,
            value=str(fields.get("value") or ""),
            part=str(fields.get("part") or ""),
            parent_id=str(fields.get("parent") or ""),
            target=fields.get("target"),
            ptype=str(fields.get("ptype") or "none"),
            exclude_id=item_id,
        )
        if kind == "prog":
            normalized["unit"] = str(fields.get("unit") or "").strip()
            try:
                normalized["quota"] = max(0, int(fields.get("quota") or 0))
            except (TypeError, ValueError):
                normalized["quota"] = 0
        self.snapshot(f"改「{item.get('action') or ''}」")
        item.update(normalized)
        item["action"] = action
        return item

    # -- item queries -----------------------------------------------------

    def items_at(self, day: str, part: str) -> list[dict[str, Any]]:
        return [i for i in self.items if i["state"] == "open" and i["kind"] == "block"
                and i["value"] == day and (i.get("part") or "am") == part]

    def items_day(self, day: str) -> list[dict[str, Any]]:
        return [i for i in self.items if i["state"] == "open" and i["kind"] == "day"
                and i["value"] == day]

    def items_week(self, week: str) -> list[dict[str, Any]]:
        return [i for i in self.items if i["state"] == "open" and i["kind"] == "week"
                and i["value"] == week]

    def soon_items(self) -> list[dict[str, Any]]:
        result = [i for i in self.items if i["state"] == "open" and i["kind"] == "soon"]
        return sorted(result, key=lambda i: str(i.get("created") or ""))

    def pending_items(self) -> list[dict[str, Any]]:
        return [i for i in self.items if i["state"] == "pending"]

    def occs_at(self, day: str, part: str = "") -> list[dict[str, Any]]:
        return [i for i in self.items if i["kind"] == "occ" and not i.get("adj")
                and i["state"] == "open" and i["date"] == day
                and (i.get("part") or "") == (part or "")]

    def open_week_count(self, start: str) -> int:
        end = add_days(start, 6)
        count = 0
        for item in self.items:
            if item["state"] != "open":
                continue
            if item["kind"] in ("block", "day") and start <= str(item.get("value") or "") <= end:
                count += 1
            elif item["kind"] == "occ" and not item.get("adj") and start <= str(item.get("date") or "") <= end:
                count += 1
        return count

    def prog_total(self, prog_id: str) -> int:
        return sum(int(i.get("inc") or 0) for i in self.items
                   if i["kind"] == "occ" and i.get("ref") == prog_id and i["state"] == "done")

    def prog_week_count(self, prog_id: str, week: str | None = None) -> int:
        target_week = week or iso_week(today_str())
        count = 0
        for item in self.items:
            if item["kind"] != "occ" or item.get("adj") or item.get("ref") != prog_id:
                continue
            if item["state"] != "done":
                continue
            day = item.get("date") or ""
            if not day and item.get("done_at"):
                stamp = local_dt(item["done_at"])
                day = fmt_date(stamp.date()) if stamp else ""
            if day and iso_week(day) == target_week:
                count += 1
        return count

    def latest_adjustment(self, prog_id: str) -> dict[str, Any] | None:
        rows = [i for i in self.items if i["kind"] == "occ" and i.get("ref") == prog_id
                and i.get("adj")]
        rows.sort(key=lambda i: str(i.get("created") or ""))
        return rows[-1] if rows else None

    def open_week_occ_count(self, prog_id: str, week: str) -> int:
        return sum(1 for i in self.items if i["kind"] == "occ" and i["state"] == "open"
                   and not i.get("adj") and not i.get("date") and i.get("week") == week
                   and i.get("ref") == prog_id)

    def pool_items(self, week: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        progs = [i for i in self.items if i["kind"] == "prog" and i["state"] == "open"
                 and i.get("ptype") == "week" and i.get("value") == week]
        occs = [i for i in self.items if i["kind"] == "occ" and i["state"] == "open"
                and not i.get("adj") and not i.get("date") and i.get("week") == week]
        weeks = self.items_week(week)
        return progs, occs, weeks

    def none_items(self) -> list[dict[str, Any]]:
        return [i for i in self.items if i["state"] == "open"
                and (i["kind"] == "none" or (i["kind"] == "prog" and i.get("ptype") == "none"))]

    def coord_of(self, item: dict[str, Any]) -> str:
        kind = item.get("kind")
        if kind == "occ":
            part = PART_LABEL.get(item.get("part") or "", "不定段")
            return f"实例 {item.get('date') or ''} {part}".strip()
        if kind == "prog":
            if item.get("ptype") == "none" or not item.get("value"):
                return "进度 · 未排"
            return f"进度 · {item.get('value')}"
        if kind == "block":
            return f"{item.get('value')} {PART_LABEL.get(item.get('part') or 'am', '上午')}"
        if kind == "soon":
            return f"近期待排 · 已等 {days_waiting(str(item.get('created') or ''))} 天"
        if kind == "none":
            return "无期限"
        return f"{KIND_LABEL.get(str(kind), str(kind))} {item.get('value') or ''}".rstrip()

    def done_stamp(self, item: dict[str, Any]) -> dict[str, Any] | None:
        when = local_dt(str(item.get("done_at") or ""))
        if when is None:
            return None
        hour = when.hour
        part = "am" if hour < 12 else ("pm" if hour < 18 else "ev")
        return {
            "date": fmt_date(when.date()),
            "part": part,
            "hhmm": f"{hour:02d}:{when.minute:02d}",
            "ts": when.timestamp(),
        }

    def done_week_data(self, start: str) -> dict[str, Any]:
        cells: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for index in range(7):
            cells[add_days(start, index)] = {"am": [], "pm": [], "ev": []}
        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        count = 0
        for item in self.items:
            if item["state"] != "done" or item["kind"] not in ("block", "day", "occ"):
                continue
            stamp = self.done_stamp(item)
            if stamp is None or stamp["date"] not in cells:
                continue
            if item["kind"] == "occ":
                if item.get("adj"):
                    continue
                ref = str(item.get("ref") or "")
                key = (ref or f"a:{item.get('action') or ''}", stamp["date"], stamp["part"])
                group = groups.get(key)
                if group is None:
                    parent = self.by_id(ref) if ref else None
                    action = (parent or {}).get("action") or item.get("action") or "目标"
                    group = {
                        "type": "group",
                        "key": "|".join(key),
                        "date": stamp["date"],
                        "part": stamp["part"],
                        "action": action,
                        "total": 0,
                        "parts": [],
                    }
                    groups[key] = group
                group["total"] += int(item.get("inc") or 0)
                group["parts"].append({"item": item, "hhmm": stamp["hhmm"], "ts": stamp["ts"]})
                count += 1
                continue
            cells[stamp["date"]][stamp["part"]].append(
                {"type": "item", "item": item, "ts": stamp["ts"]}
            )
            count += 1
        for group in groups.values():
            group["parts"].sort(key=lambda part: part["ts"])
            group["ts"] = group["parts"][0]["ts"]
            cells[group["date"]][group["part"]].append(
                {"type": "group", "group": group, "ts": group["ts"]}
            )
        for cell in cells.values():
            for part in cell.values():
                part.sort(key=lambda entry: entry["ts"])
        return {"cells": cells, "count": count, "groups": groups}

    # -- actions ----------------------------------------------------------

    def done_item(self, item_id: str) -> dict[str, Any] | None:
        item = self.by_id(item_id)
        if item is None:
            return None
        self.snapshot(f"完成「{item.get('action') or ''}」")
        item["state"] = "done"
        item["done_at"] = now_iso()
        return item

    def drop_item(self, item_id: str) -> dict[str, Any] | None:
        item = self.by_id(item_id)
        if item is None:
            return None
        self.snapshot(f"放弃「{item.get('action') or ''}」")
        item["state"] = "dropped"
        item["done_at"] = now_iso()
        return item

    def pend_item(self, item_id: str) -> dict[str, Any] | None:
        item = self.by_id(item_id)
        if item is None:
            return None
        self.snapshot(f"暂缓「{item.get('action') or ''}」")
        item["state"] = "pending"
        item.pop("done_at", None)
        return item

    def resume_item(self, item_id: str) -> dict[str, Any] | None:
        item = self.by_id(item_id)
        if item is None:
            return None
        self.snapshot(f"恢复「{item.get('action') or ''}」")
        item["state"] = "open"
        item.pop("done_at", None)
        return item

    def has_block(self, day: str, part: str) -> bool:
        overrides = self.data["availability"].get("overrides") or {}
        day_values = overrides.get(day)
        if isinstance(day_values, dict) and isinstance(day_values.get(part), bool):
            return bool(day_values[part])
        weekly = self.data["availability"].get("weekly") or {}
        week_values = weekly.get(str(dow_of(day)))
        if isinstance(week_values, dict) and isinstance(week_values.get(part), bool):
            return bool(week_values[part])
        return True

    def toggle_block(self, day: str, part: str) -> bool:
        self.snapshot(f"改课表 {day}")
        overrides = self.data["availability"].setdefault("overrides", {})
        day_values = overrides.setdefault(day, {})
        day_values[part] = not self.has_block(day, part)
        return bool(day_values[part])

    def shift_item(self, item_id: str, direction: int) -> bool:
        item = self.by_id(item_id)
        if item is None or item["kind"] not in ("block", "day", "week", "month", "year"):
            return False
        units = {
            "block": ("前一天", "后一天"),
            "day": ("前一天", "后一天"),
            "week": ("前一周", "后一周"),
            "month": ("前一月", "后一月"),
            "year": ("前一年", "后一年"),
        }[item["kind"]]
        self.snapshot(f"{(units[0] if direction < 0 else units[1])}「{item.get('action') or ''}」")
        if item["kind"] in ("block", "day"):
            item["value"] = add_days(str(item["value"]), direction)
        elif item["kind"] == "week":
            item["value"] = shift_week(str(item["value"]), direction)
        elif item["kind"] == "month":
            item["value"] = shift_month(str(item["value"]), direction)
        else:
            item["value"] = shift_year(str(item["value"]), direction)
        return True

    def _spawn_occ(self, parent: dict[str, Any], day: str, part: str, week: str) -> dict[str, Any]:
        occ = self._new_item({
            "action": parent.get("action") or "",
            "kind": "occ",
            "ref": parent["id"],
            "date": day,
            "part": part,
            "week": week,
            "value": "",
            "parent": "",
            "ptype": "",
            "inc": 0,
        })
        self.items.append(occ)
        return occ

    def spawn_occ(self, prog_id: str, day: str, part: str = "") -> dict[str, Any] | None:
        parent = self.by_id(prog_id)
        if parent is None:
            return None
        return self._spawn_occ(parent, day, part, "")

    def spawn_occ_week(self, prog_id: str, week: str) -> dict[str, Any] | None:
        parent = self.by_id(prog_id)
        if parent is None:
            return None
        return self._spawn_occ(parent, "", "", week)

    def assign_to(self, item_id: str, day: str, part: str) -> bool:
        item = self.by_id(item_id)
        if item is None:
            return False
        if item["kind"] == "prog":
            duplicate = any(other["kind"] == "occ" and other.get("ref") == item_id
                            and other.get("date") == day and (other.get("part") or "") == part
                            for other in self.items)
            if duplicate:
                return False
            self.snapshot(f"排「{item.get('action') or ''}」一次")
            self._spawn_occ(item, day, part, "")
            return True
        self.snapshot(f"「{item.get('action') or ''}」落到格子")
        item["kind"] = "block"
        item["value"] = day
        item["part"] = part
        return True

    def drop_on(self, item_id: str, kind: str, value: str = "", part: str = "") -> bool:
        item = self.by_id(item_id)
        if item is None:
            return False
        if item["kind"] == "prog":
            if kind in ("block", "day"):
                wanted_part = "" if kind == "day" else (part or "")
                duplicate = any(other["kind"] == "occ" and other.get("ref") == item_id
                                and other.get("date") == value
                                and (other.get("part") or "") == wanted_part
                                for other in self.items)
                if duplicate:
                    return False
                self.snapshot(f"排「{item.get('action') or ''}」一次")
                self._spawn_occ(item, value, wanted_part, "")
                return True
            if kind == "week":
                duplicate = any(other["kind"] == "occ" and other["state"] == "open"
                                and other.get("ref") == item_id and other.get("week") == value
                                and not other.get("date") for other in self.items)
                if duplicate:
                    return False
                self.snapshot(f"「{item.get('action') or ''}」本周 +1")
                self._spawn_occ(item, "", "", value)
                return True
            self.snapshot(f"把「{item.get('action') or ''}」收回无期限")
            item["ptype"] = "none"
            item["value"] = ""
            return True
        if item["kind"] == "occ":
            if kind in ("block", "day"):
                self.snapshot(f"挪「{item.get('action') or ''}」的实例")
                item["date"] = value
                item["part"] = "" if kind == "day" else (part or "")
                item["week"] = ""
                return True
            if kind == "week":
                self.snapshot(f"把「{item.get('action') or ''}」的实例挪到本周")
                item["week"] = value
                item["date"] = ""
                item["part"] = ""
                return True
            return False
        self.snapshot(f"移动「{item.get('action') or ''}」")
        item["kind"] = kind
        item["value"] = value or ""
        item["part"] = part or ""
        return True

    def complete_occ(self, item_id: str, inc: int = 1) -> bool:
        item = self.by_id(item_id)
        if item is None or item["kind"] != "occ":
            return False
        inc = int(inc)
        if inc <= 0:
            return False
        self.snapshot(f"推进「{item.get('action') or ''}」+{inc}")
        item["state"] = "done"
        item["inc"] = inc
        item["done_at"] = now_iso()
        return True

    def manual_increment(self, prog_id: str, inc: int = 1) -> bool:
        prog = self.by_id(prog_id)
        if prog is None or prog["kind"] != "prog":
            return False
        inc = int(inc)
        if inc <= 0:
            return False
        self.snapshot(f"推进「{prog.get('action') or ''}」+{inc}")
        self._new_done_occ(prog, inc)
        return True

    def _new_done_occ(self, prog: dict[str, Any], inc: int, **extra: Any) -> dict[str, Any]:
        stamp = now_iso()
        fields = {
            "action": prog.get("action") or "",
            "kind": "occ",
            "ref": prog["id"],
            "date": today_str(),
            "part": "",
            "value": "",
            "parent": "",
            "state": "done",
            "inc": inc,
            "done_at": stamp,
            "created": stamp,
            "target": None,
            "unit": "",
            "quota": 0,
            "ptype": "",
        }
        fields.update(extra)
        item = self._new_item(fields)
        self.items.append(item)
        return item

    def adjust_prog(self, prog_id: str, total: int, unit: str = "", note: str = "") -> bool:
        prog = self.by_id(prog_id)
        if prog is None or prog["kind"] != "prog":
            return False
        try:
            new_total = int(total)
        except (TypeError, ValueError) as exc:
            raise ValueError("累计要填一个非负整数") from exc
        if new_total < 0:
            raise ValueError("累计要填一个非负整数")
        current = self.prog_total(prog_id)
        new_unit = str(unit or "").strip() or str(prog.get("unit") or "")
        note = str(note or "").strip()
        diff = new_total - current
        if diff == 0 and new_unit == (prog.get("unit") or "") and not note:
            return False
        old_unit = str(prog.get("unit") or "")
        self.snapshot(f"改「{prog.get('action') or ''}」计法 {current} → {new_total}")
        prog["unit"] = new_unit
        self._new_done_occ(prog, diff, adj=True, note=note, unitFrom=old_unit, unitTo=new_unit)
        return True

    def schedule_reading(self, plan_id: str, item_id: str, title: str, week: str) -> dict[str, Any] | None:
        ref = f"reading:{plan_id}/{item_id}"
        if any(i.get("ref") == ref and i["state"] == "open" for i in self.items):
            return None
        return self.add_item({"action": f"读：{title}", "kind": "week", "value": week, "ref": ref})

    def is_reading_ref(self, item: dict[str, Any]) -> bool:
        return str(item.get("ref") or "").startswith("reading:")

    def counts_for_footer(self) -> tuple[int, list[tuple[str, int]]]:
        open_items = [i for i in self.items if i["state"] == "open"]
        return len(open_items), [
            (KIND_LABEL[k], sum(1 for i in open_items if i["kind"] == k))
            for k in ("block", "day", "week", "month", "year", "soon", "none")
        ]
