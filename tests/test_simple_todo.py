from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "simple_todo"))

from simple_todo import activate  # noqa: E402
from simple_todo.model import (  # noqa: E402
    TodoError,
    TodoStore,
    current_week,
    default_value,
    normalize_value,
)
from category_app.commands import CommandRegistry  # noqa: E402
from category_app.plugin_api import PageRegistry, PluginContext  # noqa: E402


class FakeHost:
    def __init__(self) -> None:
        self.opened: list[str] = []

    def open_file(self, file_id: int, *, new_tab: bool = True) -> None:
        pass

    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None:
        pass

    def open_editor(self, path: str) -> None:
        pass

    def open_multae(self, path: str) -> None:
        pass

    def open_page(self, page_id: str) -> None:
        self.opened.append(page_id)

    def refresh(self) -> None:
        pass

    def notify(self, message: str) -> None:
        pass

    def list_tags(self) -> list[dict[str, object]]:
        return []

    def list_files(self) -> list[dict[str, object]]:
        return []


def test_time_values_are_validated() -> None:
    assert normalize_value("day", "2026-11-29") == "2026-11-29"
    assert normalize_value("week", "2026-W48") == "2026-W48"
    assert normalize_value("month", "2026-11") == "2026-11"
    assert normalize_value("year", "2026") == "2026"
    assert normalize_value("soon", "") == ""
    assert normalize_value("none", "") == ""
    assert default_value("week") == current_week()

    for kind, value in [
        ("day", "2026-02-30"),
        ("week", "2026-W99"),
        ("month", "2026-13"),
        ("year", "26"),
    ]:
        with pytest.raises(TodoError):
            normalize_value(kind, value)


def test_store_roundtrip_filters_and_undo(tmp_path: Path) -> None:
    path = tmp_path / "tasks.json"
    store = TodoStore(path)
    soon = store.add("等排期的任务", "soon")
    day = store.add("某天的任务", "day", "2026-11-29")
    week = store.add("本周任务", "week", current_week())
    assert store.counts()["open"] == 3
    assert [item["id"] for item in store.visible("soon")] == [soon["id"]]

    store.set_state(day["id"], "done")
    assert store.counts()["done"] == 1
    assert [item["id"] for item in store.visible("done")] == [day["id"]]
    assert store.visible("open")[0]["id"] in {soon["id"], week["id"]}

    undo_label = store.undo()
    assert "完成" in undo_label
    assert store.get(day["id"])["state"] == "open"
    assert store.get(day["id"])["done_at"] == ""

    reloaded = TodoStore(path)
    assert {item["text"] for item in reloaded.items} == {
        "等排期的任务",
        "某天的任务",
        "本周任务",
    }

    store.delete(week["id"])
    assert store.get(week["id"]) is None
    store.undo()
    assert store.get(week["id"]) is not None


def test_pending_and_dropped_states(tmp_path: Path) -> None:
    store = TodoStore(tmp_path / "tasks.json")
    item = store.add("稍后再说", "none")
    store.set_state(item["id"], "pending")
    assert store.counts()["pending"] == 1
    assert store.visible("pending")[0]["id"] == item["id"]

    store.set_state(item["id"], "dropped")
    assert store.counts()["pending"] == 0
    assert store.visible("dropped")[0]["id"] == item["id"]

    store.set_state(item["id"], "open")
    assert store.get(item["id"])["state"] == "open"
    assert store.get(item["id"])["done_at"] == ""


def test_invalid_input_is_rejected(tmp_path: Path) -> None:
    store = TodoStore(tmp_path / "tasks.json")
    with pytest.raises(TodoError):
        store.add("", "none")
    with pytest.raises(TodoError):
        store.add("坏日期", "day", "2026-99-99")
    item = store.add("有效", "none")
    with pytest.raises(TodoError):
        store.update(item["id"], text="", kind="none", value="")
    store.undo()
    with pytest.raises(TodoError):
        store.undo()


def test_plugin_registers_page() -> None:
    host = FakeHost()
    context = PluginContext("simple_todo", host, CommandRegistry(), PageRegistry())
    activate(context)

    page = context.pages.get("simple_todo.board")
    assert page is not None
    assert page.title == "Simple Todo"
    assert page.factory.__name__ == "build_page"


def test_broken_file_does_not_crash(tmp_path: Path) -> None:
    path = tmp_path / "tasks.json"
    path.write_text("{not json", encoding="utf-8")
    store = TodoStore(path)
    assert store.items == []
    assert "无法读取" in store.error
    item = store.add("仍可新增", "soon")
    assert store.get(item["id"]) is not None
