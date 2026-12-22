from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "per_board"))

from category_app.commands import CommandRegistry  # noqa: E402
from category_app.plugin_api import PageRegistry, PluginContext  # noqa: E402


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _source_per(tmp_path: Path) -> Path:
    source = tmp_path / "source"
    _write_json(
        source / "data.json",
        {
            "version": 1,
            "availability": {"weekly": {}, "overrides": {}},
            "items": [
                {
                    "id": "p1",
                    "action": "完整 per 原有任务",
                    "kind": "day",
                    "value": "2026-12-20",
                    "state": "open",
                }
            ],
        },
    )
    return source


def _source_tasks(path: Path) -> None:
    _write_json(
        path,
        {
            "version": 1,
            "items": [
                {
                    "id": "s1",
                    "text": "paper + 报告",
                    "kind": "soon",
                    "value": "",
                    "state": "open",
                    "created": "2026-12-01T09:00:00+00:00",
                },
                {
                    "id": "s2",
                    "text": "写错题本",
                    "kind": "week",
                    "value": "2026-W50",
                    "state": "done",
                    "created": "2026-12-02T09:00:00+00:00",
                    "done_at": "2026-12-15T08:00:00+00:00",
                },
                {
                    "id": "bad",
                    "text": "坏任务",
                    "kind": "century",
                    "value": "",
                    "state": "open",
                },
            ],
        },
    )


def test_migration_seeds_per_data_and_merges_simple_todo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from category_per.migration import migrate_once

    source = _source_per(tmp_path)
    tasks = tmp_path / "tasks.json"
    _source_tasks(tasks)
    target = tmp_path / "home"
    monkeypatch.setenv("CATEGORY_PER_IMPORT", str(source))
    monkeypatch.setenv("SIMPLE_TODO_DATA", str(tasks))
    monkeypatch.setenv("CATEGORY_PER_HOME", str(target))
    before = (source / "data.json").read_text(encoding="utf-8")

    report = migrate_once(target)

    assert report["seeded_from"] == str(source / "data.json")
    assert report["simple_imported"] == 2
    assert report["simple_skipped"] == 1
    data = json.loads((target / "data.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in data["items"]] == ["p1", "s1", "s2"]
    soon = data["items"][1]
    assert soon["action"] == "paper + 报告"
    assert soon["kind"] == "soon"
    assert soon["ptype"] == "none"
    assert data["items"][2]["done_at"] == "2026-12-15T08:00:00+00:00"
    assert (source / "data.json").read_text(encoding="utf-8") == before
    assert (target / "imports.json").exists()

    # The marker makes the import one-shot; later source edits are ignored.
    _write_json(tasks, {"version": 1, "items": [{"id": "later", "text": "later", "kind": "soon", "state": "open"}]})
    second = migrate_once(target)
    assert second["skipped"] is True
    reloaded = json.loads((target / "data.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in reloaded["items"]] == ["p1", "s1", "s2"]


def test_existing_per_data_is_merged_without_replacing_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from category_per.migration import migrate_once

    target = tmp_path / "home"
    _write_json(
        target / "data.json",
        {
            "version": 1,
            "availability": {"weekly": {}, "overrides": {}},
            "items": [{"id": "existing", "action": "已有", "kind": "none", "state": "open"}],
        },
    )
    tasks = tmp_path / "tasks.json"
    _write_json(tasks, {"version": 1, "items": [{"id": "existing", "text": "冲突 id", "kind": "soon", "state": "open"}]})
    monkeypatch.setenv("SIMPLE_TODO_DATA", str(tasks))

    report = migrate_once(target)

    assert report["simple_imported"] == 1
    data = json.loads((target / "data.json").read_text(encoding="utf-8"))
    assert [item["id"] for item in data["items"]][0] == "existing"
    assert data["items"][1]["action"] == "冲突 id"
    assert data["items"][1]["id"] != "existing"


def test_broken_existing_data_is_not_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from category_per.migration import MigrationError, migrate_once

    target = tmp_path / "home"
    target.mkdir()
    broken = target / "data.json"
    broken.write_text("{broken", encoding="utf-8")
    monkeypatch.setenv("SIMPLE_TODO_DATA", str(tmp_path / "missing.json"))

    with pytest.raises(MigrationError):
        migrate_once(target)
    assert broken.read_text(encoding="utf-8") == "{broken"


def test_store_roundtrip(tmp_path: Path) -> None:
    from category_per.model import Model
    from category_per.store import Store

    home = tmp_path / "home"
    store = Store(home)
    model = Model(store.load())
    model.add_item({"action": "写测试", "kind": "day", "value": "2026-12-15"})
    assert store.save(model.data)

    file_store = Store(home)
    loaded = file_store.load()
    assert [item["action"] for item in loaded["items"]] == ["写测试"]


def test_migration_does_not_scan_a_source_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from category_per import migration

    fake_module = tmp_path / "category" / "plugins" / "per_board" / "category_per" / "migration.py"
    fake_module.parent.mkdir(parents=True)
    _write_json(
        tmp_path / "per" / "data.json",
        {"version": 1, "availability": {"weekly": {}, "overrides": {}}, "items": []},
    )
    monkeypatch.setattr(migration, "__file__", str(fake_module))
    for key in ("CATEGORY_PER_IMPORT", "PER_HOME", "SIMPLE_TODO_DATA"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    home = tmp_path / "home"
    report = migration.migrate_once(home)
    assert report["seeded_from"] == ""
    assert report["simple_imported"] == 0
    assert not (home / "data.json").exists()


def test_native_page_defers_font_size_to_the_application() -> None:
    from category_per import ui

    assert "font-size" not in ui._CSS
    assert "font:" not in ui._CSS


def test_sidebar_width_leaves_room_for_the_whole_week() -> None:
    from category_per import ui

    assert ui._sidebar_width_for(1280) == 320
    assert ui._sidebar_width_for(880) == 280
    assert ui._sidebar_width_for(760) == 260


@pytest.mark.parametrize(
    ("selected_kind", "part", "avail", "done", "expected"),
    [
        ("week", "am", False, False, True),
        ("prog", "ev", False, False, True),
        ("week", "__day", False, False, False),
        ("week", "xx", False, False, False),
        ("week", "am", True, False, False),
        ("week", "am", False, True, False),
        ("day", "am", False, False, False),
        (None, "am", False, False, False),
    ],
)
def test_cell_accepts_selected_items_only_on_week_parts(
    selected_kind: str | None,
    part: str,
    avail: bool,
    done: bool,
    expected: bool,
) -> None:
    from category_per import ui

    selected = None if selected_kind is None else {"kind": selected_kind}
    assert (
        ui._cell_accepts_selected(selected, part, avail_mode=avail, done=done)
        is expected
    )


def test_plugin_registers_the_per_page() -> None:
    from category_per import activate

    class Host:
        def open_file(self, file_id: int, *, new_tab: bool = True) -> None:
            pass

        def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None:
            pass

        def open_editor(self, path: str) -> None:
            pass

        def open_multae(self, path: str) -> None:
            pass

        def embed_multae(self, path: str, **kwargs: object) -> object:
            return object()

        def open_page(self, page_id: str) -> None:
            pass

        def refresh(self) -> None:
            pass

        def notify(self, message: str) -> None:
            pass

        def list_tags(self) -> list[dict[str, object]]:
            return []

        def list_files(self) -> list[dict[str, object]]:
            return []

        def plugin_settings(self, name: str) -> dict[str, object]:
            return {}

        def update_plugin_settings(self, name: str, values: dict[str, object]) -> None:
            pass

    context = PluginContext("per", Host(), CommandRegistry(), PageRegistry())
    activate(context)
    page = context.pages.get("per.board")
    assert page is not None
    assert page.title == "per"
    assert page.factory.__name__ == "build_page"
