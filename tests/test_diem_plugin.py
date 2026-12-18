from __future__ import annotations

import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "diem_board"))

from category_app.commands import CommandRegistry  # noqa: E402
from category_app.plugin_api import PluginManager  # noqa: E402
from multae import MediaItem, MultaeReader, write_v1_document  # noqa: E402

from category_diem import activate  # noqa: E402
from category_diem.dates import (  # noqa: E402
    last_year_today,
    month_grid,
    shift_month,
    weekday_name,
)
from category_diem.store import DiarySealedError, DiaryStore, default_home  # noqa: E402


class Entry:
    def __init__(self, name: str, target: object) -> None:
        self.name = name
        self._target = target

    def load(self) -> object:
        return self._target


def _write(
    path: Path,
    text: str,
    *,
    media: tuple[MediaItem, ...] = (),
    include_orphans: bool = False,
) -> None:
    write_v1_document(
        path,
        text,
        list(media),
        allow_empty=True,
        include_orphans=include_orphans,
    )


def test_month_grid_is_monday_first_and_always_six_weeks() -> None:
    days = month_grid(date(2024, 2, 1))
    assert len(days) == 42
    assert days[0] == date(2024, 1, 29)
    assert days[0].weekday() == 0
    assert days[-1] == date(2024, 3, 10)
    assert weekday_name(date(2024, 2, 15)) == "星期四"
    assert shift_month(date(2024, 1, 31), 1) == date(2024, 2, 1)
    assert shift_month(date(2024, 3, 1), -1) == date(2024, 2, 1)
    assert shift_month(date(2024, 12, 1), 1) == date(2025, 1, 1)


def test_last_year_today_keeps_month_day_and_handles_leap_day() -> None:
    assert last_year_today(date(2026, 12, 18)) == date(2025, 12, 18)
    assert last_year_today(date(2024, 2, 29)) == date(2023, 2, 28)


def test_store_creates_today_in_its_cache_and_database(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    today = date(2026, 12, 20)
    path = store.ensure_day(today)
    assert path == home / "cache" / "2026-12-20.multae"
    assert store.db_path.is_file()
    assert not (home / "2026-12-20.multae").exists()
    assert store.text_for(today) == ""
    assert store.state_for(today) == "open"
    reader = MultaeReader(path)
    try:
        assert len(reader.packets) == 0
    finally:
        reader.close()
    assert store.nonempty_dates() == set()
    assert store.history_dates(today) == []


def test_store_imports_legacy_multae_and_counts_content(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    home.mkdir(parents=True)
    _write(home / "2026-12-18.multae", "  \n")
    _write(home / "2026-12-19.multae", "昨天")
    _write(
        home / "2026-12-17.multae",
        "  \n",
        media=(MediaItem(data=b"image", mime="image/png"),),
        include_orphans=True,
    )
    (home / "2026-12-16.multae").write_bytes(b"broken")
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    assert store.is_day_nonempty(date(2026, 12, 18)) is False
    assert store.is_day_nonempty(date(2026, 12, 19)) is True
    assert store.text_for(date(2026, 12, 19)) == "昨天"
    assert store.text_for(date(2026, 12, 17)) == ""
    assert store.nonempty_dates() == {date(2026, 12, 17), date(2026, 12, 19)}
    assert store.history_dates(date(2026, 12, 20)) == [
        date(2026, 12, 19),
        date(2026, 12, 17),
    ]
    assert store.body_for(date(2026, 12, 19)) is not None
    assert store.body_for(date(2026, 12, 16)) is None
    cache = store.materialize(date(2026, 12, 19))
    assert cache is not None
    reader = MultaeReader(cache)
    try:
        assert reader.read_packet(reader.packets[0].packet_id).decode() == "昨天"
    finally:
        reader.close()
    assert (home / "2026-12-16.multae").read_bytes() == b"broken"


def test_store_syncs_editor_cache_and_reopens_from_database(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 19)
    path = store.ensure_day(day)
    _write(path, "# 昨天\n\n今天写下的内容")
    store.sync_from_cache(day)
    assert store.is_day_nonempty(day) is True
    assert store.text_for(day) == "# 昨天\n\n今天写下的内容"

    reopened = DiaryStore(home, legacy_dir=None)
    reopened.ensure_ready()
    assert reopened.text_for(day) == "# 昨天\n\n今天写下的内容"
    cache = reopened.materialize(day)
    assert cache is not None
    reader = MultaeReader(cache)
    try:
        assert "今天写下的内容" in reader.read_packet(reader.packets[0].packet_id).decode()
    finally:
        reader.close()


def test_legacy_per_diaries_import_once_and_keep_old_files(tmp_path: Path) -> None:
    legacy = tmp_path / "per" / "diary"
    home = tmp_path / "diem"
    legacy.mkdir(parents=True)
    (legacy / "2026-12-18.md").write_text("# 旧日记\n\n内容\n", encoding="utf-8")
    existing = home / "2026-12-19.multae"
    home.mkdir(parents=True)
    _write(existing, "Diem 已存在")
    legacy_second = legacy / "2026-12-19.md"
    legacy_second.write_text("per 旧版本", encoding="utf-8")

    store = DiaryStore(home, legacy_dir=legacy)
    store.ensure_ready()
    assert store.import_marker.is_file()
    assert "旧日记" in (store.text_for(date(2026, 12, 18)) or "")
    assert store.text_for(date(2026, 12, 19)) == "Diem 已存在"
    assert not (home / "2026-12-18.multae").exists()
    assert (legacy / "2026-12-18.md").exists()
    assert existing.is_file()

    later = legacy / "2026-12-20.md"
    later.write_text("后来才出现的旧文件", encoding="utf-8")
    DiaryStore(home, legacy_dir=legacy).ensure_ready()
    assert store.text_for(date(2026, 12, 20)) is None


def test_legacy_standalone_per_diaries_are_imported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "xdg"
    legacy = data_root / "per" / "diary"
    legacy.mkdir(parents=True)
    (legacy / "2026-12-18.md").write_text("# 更早的 per\n\n旧内容\n", encoding="utf-8")
    monkeypatch.setenv("XDG_DATA_HOME", str(data_root))
    monkeypatch.setenv("CATEGORY_DIEM_HOME", str(tmp_path / "diem"))
    for name in ("CATEGORY_PER_HOME", "PER_HOME", "CATEGORY_PER_IMPORT"):
        monkeypatch.delenv(name, raising=False)

    store = DiaryStore()
    store.ensure_ready()
    assert store.import_marker.is_file()
    assert "更早的 per" in (store.text_for(date(2026, 12, 18)) or "")
    assert store.history_dates(date(2026, 12, 19)) == [date(2026, 12, 18)]
    assert not (store.home / "2026-12-18.multae").exists()
    assert (legacy / "2026-12-18.md").exists()


def test_sealed_entries_reject_edits(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    old = date(2026, 12, 18)
    old_path = store.ensure_day(old)
    _write(old_path, "旧的一天")
    store.sync_from_cache(old)
    yesterday = date(2026, 12, 19)
    yesterday_path = store.ensure_day(yesterday)
    _write(yesterday_path, "昨天")
    store.sync_from_cache(yesterday)

    assert store.state_for(old) == "open"
    assert store.seal_due(date(2026, 12, 20)) == 1
    assert store.state_for(old) == "sealed"
    assert store.state_for(yesterday) == "open"
    with pytest.raises(DiarySealedError):
        store.ensure_day(old)
    with pytest.raises(DiarySealedError):
        store.sync_from_cache(old)
    assert store.text_for(old) == "旧的一天"

    assert store.seal(yesterday) is True
    assert store.seal(yesterday) is False
    assert store.state_for(yesterday) == "sealed"
    with pytest.raises(DiarySealedError):
        store.ensure_day(yesterday)


def test_pending_queue_lists_only_pending_tags_and_summary(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    path = store.ensure_day(day)
    _write(path, "旧信和窗边的光")
    store.sync_from_cache(day)
    other = date(2026, 12, 19)
    other_path = store.ensure_day(other)
    _write(other_path, "普通的一天")
    store.sync_from_cache(other)
    now = "2026-12-19T00:00:00+00:00"
    with sqlite3.connect(store.db_path) as connection:
        tag_id = connection.execute(
            "INSERT INTO tags(name, created_at) VALUES (?, ?)", ("窗边的光", now)
        ).lastrowid
        connection.execute(
            "INSERT INTO entry_tags"
            " (entry_date, tag_id, state, similarity, source, created_at)"
            " VALUES (?, ?, 'pending', 0.63, 'probe', ?)",
            (day.isoformat(), tag_id, now),
        )
        connection.execute(
            "UPDATE entries SET summary = ?, summary_state = 'pending' WHERE date = ?",
            ("你终于允许自己，不必用一个答案证明什么。", day.isoformat()),
        )
        other_tag = connection.execute(
            "INSERT INTO tags(name, created_at) VALUES (?, ?)", ("普通", now)
        ).lastrowid
        connection.execute(
            "INSERT INTO entry_tags"
            " (entry_date, tag_id, state, similarity, source, created_at)"
            " VALUES (?, ?, 'confirmed', 0.40, 'probe', ?)",
            (other.isoformat(), other_tag, now),
        )

    assert store.summary_for(day) == (
        "你终于允许自己，不必用一个答案证明什么。",
        "pending",
    )
    assert store.pending_count() == 2
    entries = store.pending_entries()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["day"] == day
    assert entry["summary"] == "你终于允许自己，不必用一个答案证明什么。"
    assert entry["summary_state"] == "pending"
    tags = entry["tags"]
    assert isinstance(tags, list)
    assert tags == [
        {
            "tag_id": tag_id,
            "name": "窗边的光",
            "similarity": 0.63,
            "source": "probe",
        }
    ]

    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE entries SET summary_state = 'confirmed' WHERE date = ?",
            (day.isoformat(),),
        )
        connection.execute(
            "UPDATE entry_tags SET state = 'confirmed' WHERE entry_date = ?",
            (day.isoformat(),),
        )
    assert store.pending_count() == 0
    assert store.pending_entries() == []
    assert store.summary_for(day) == (
        "你终于允许自己，不必用一个答案证明什么。",
        "confirmed",
    )
    assert store.summary_for(other) == ("", "none")


def test_home_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CATEGORY_DIEM_HOME", str(tmp_path / "custom"))
    assert default_home() == tmp_path / "custom"


def test_plugin_registers_a_diem_page() -> None:
    class Plugin:
        def activate(self, context) -> None:
            activate(context)

    manager = PluginManager(CommandRegistry())
    loaded, failures = manager.load(object(), entries=[Entry("diem", Plugin)])
    assert not failures
    page = manager.pages.get("diem.diary")
    assert page is not None
    assert page.title == "Diem"
    assert loaded[0].page_ids == ("diem.diary",)
    assert not loaded[0].command_ids
