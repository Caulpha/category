from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "per_board"))

from category_per.model import (  # noqa: E402
    Model,
    blank_data,
    shift_week,
    today_str,
    week_start_of,
)


def test_done_week_groups_progress_occurrences() -> None:
    model = Model(blank_data())
    prog = model.add_item({"action": "跑步", "kind": "prog", "ptype": "none", "target": 10})
    day = today_str()
    for _ in range(2):
        occ = model.spawn_occ(prog["id"], day, "am")
        assert occ is not None
        assert model.complete_occ(occ["id"], 1)

    data = model.done_week_data(week_start_of(day))
    entries = [
        entry for part in ("am", "pm", "ev") for entry in data["cells"][day][part]
    ]
    assert len(entries) == 1
    assert entries[0]["type"] == "group"
    group = entries[0]["group"]
    assert group["action"] == "跑步"
    assert group["total"] == 2
    assert len(group["parts"]) == 2


def test_progress_week_occurrences_and_drop_duplicates() -> None:
    model = Model(blank_data())
    prog = model.add_item({"action": "练习", "kind": "prog", "ptype": "week", "value": "2026-W51"})
    assert model.drop_on(prog["id"], "week", "2026-W51")
    assert not model.drop_on(prog["id"], "week", "2026-W51")
    assert model.open_week_occ_count(prog["id"], "2026-W51") == 1
    assert model.drop_on(prog["id"], "block", "2026-12-15", "am")
    assert not model.drop_on(prog["id"], "block", "2026-12-15", "am")
    assert len(model.occs_at("2026-12-15", "am")) == 1


def test_availability_toggle_and_week_shift() -> None:
    model = Model(blank_data())
    assert model.has_block("2026-12-15", "am")
    assert not model.toggle_block("2026-12-15", "am")
    assert not model.has_block("2026-12-15", "am")
    assert model.toggle_block("2026-12-15", "am")
    item = model.add_item({"action": "周计划", "kind": "week", "value": "2026-W51"})
    assert model.shift_item(item["id"], 1)
    assert item["value"] == "2026-W52"


def test_shift_week_handles_year_boundary() -> None:
    assert shift_week("2026-W53", 1) == "2027-W01"
    assert shift_week("2027-W01", -1) == "2026-W53"
