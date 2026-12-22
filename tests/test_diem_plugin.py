from __future__ import annotations

import json
import sqlite3
import sys
import urllib.error
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins" / "diem_board"))

from category_app.commands import CommandRegistry  # noqa: E402
from category_app.plugin_api import PluginManager  # noqa: E402
from multae import MediaItem, MultaeReader, write_v1_document  # noqa: E402

from category_diem import activate  # noqa: E402
from category_diem.dates import (  # noqa: E402
    month_grid,
    shift_month,
    weekday_name,
)
from category_diem.model import DiaryInvariantError, DiaryValidationError  # noqa: E402
from category_diem.generation import (  # noqa: E402
    AISettings,
    GenerationService,
    OpenAICompatibleClient,
)
from category_diem.store import (  # noqa: E402
    DiarySealedError,
    DiaryStore,
    _SCHEMA_V1,
    default_home,
)


class Entry:
    def __init__(self, name: str, target: object) -> None:
        self.name = name
        self._target = target

    def load(self) -> object:
        return self._target


class FakeChatClient:
    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete_json(
        self, system_prompt: str, user_prompt: str
    ) -> dict[str, Any]:
        self.calls.append((system_prompt, user_prompt))
        if not self.replies:
            raise AssertionError("unexpected provider request")
        return self.replies.pop(0)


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


def _sync_day(store: DiaryStore, day: date, text: str) -> Path:
    path = store.ensure_day(day)
    _write(path, text)
    store.sync_from_cache(day)
    return path


def _tables(store: DiaryStore) -> set[str]:
    with sqlite3.connect(store.db_path) as connection:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }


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


def test_sealing_empty_day_discards_entry_and_cache(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 19)
    path = store.ensure_day(day)
    assert path.is_file()
    assert store.is_day_nonempty(day) is False

    assert store.seal(day) is False
    assert store.state_for(day) is None
    assert store.body_for(day) is None
    assert not path.exists()
    assert store.nonempty_dates() == set()
    with pytest.raises(KeyError):
        store.seal(day)


def test_seal_due_discards_empty_days_without_counting_them(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    today = date(2026, 12, 21)

    empty_open = date(2026, 12, 18)
    empty_open_path = store.ensure_day(empty_open)
    empty_sealed = date(2026, 12, 17)
    empty_sealed_path = store.ensure_day(empty_sealed)
    sealed_at = "2026-12-20T00:00:00+00:00"
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE entries SET state = 'sealed', sealed_at = ?, updated_at = ?"
            " WHERE date = ?",
            (sealed_at, sealed_at, empty_sealed.isoformat()),
        )
    yesterday_empty = date(2026, 12, 20)
    yesterday_empty_path = store.ensure_day(yesterday_empty)
    content_old = date(2026, 12, 19)
    _sync_day(store, content_old, "旧的一天")

    assert store.seal_due(today) == 1

    for day, path in (
        (empty_open, empty_open_path),
        (empty_sealed, empty_sealed_path),
    ):
        assert store.state_for(day) is None
        assert store.body_for(day) is None
        assert not path.exists()
    assert store.state_for(yesterday_empty) == "open"
    assert yesterday_empty_path.is_file()
    assert store.state_for(content_old) == "sealed"


def test_discarding_empty_day_drops_its_summaries(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    _sync_day(store, day, "旧日记")
    store.create_summary(day, "event", "旧总结", ["运动"])
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE entries SET has_content = 0, text = '' WHERE date = ?",
            (day.isoformat(),),
        )

    assert store.seal(day) is False
    assert store.state_for(day) is None
    assert store.summaries(day) == []
    tables = _tables(store)
    assert "summary_revisions" not in tables
    assert "summary_revision_tags" not in tables


def test_summary_items_confirm_independently_and_guard_last_summary(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    _sync_day(store, day, "旧信和窗边的光")
    assert store.generation_candidates() == []
    assert store.seal(day) is True
    assert store.generation_candidates() == [day]
    summary_id = store.create_summary(
        day, "event", "收拾旧信", [("窗边的光", "theme")]
    )
    summaries = store.summaries(day)
    assert len(summaries) == 1
    summary = summaries[0]
    assert summary["kind"] == "event"
    assert summary["state"] == "pending"
    tags = summary["tags"]
    assert isinstance(tags, list)
    assert [tag["name"] for tag in tags] == ["窗边的光"]
    group_id = int(tags[0]["group_id"])
    assert store.pending_counts() == {
        "summaries": 1,
        "tags": 1,
        "links": 1,
        "total": 3,
    }
    assert store.confirmed_occurrence_count(group_id) == 0

    store.confirm_summary(summary_id)
    assert store.pending_counts()["summaries"] == 0
    assert store.confirmed_occurrence_count(group_id) == 0
    assert store.confirm_link(summary_id, "窗边的光") == 1
    assert store.pending_counts()["links"] == 0
    assert store.confirmed_occurrence_count(group_id) == 0
    store.confirm_tag(group_id)
    assert store.pending_count() == 0
    assert store.confirmed_occurrence_count(group_id) == 1
    assert store.generation_candidates() == []

    assert store.update_summary(summary_id, body="换成新的想法") is True
    updated = store.summary_item(summary_id)
    assert updated is not None
    assert updated["state"] == "pending"
    assert store.confirmed_occurrence_count(group_id) == 0
    assert store.summary_for(day) == ("换成新的想法", "pending")
    with pytest.raises(DiaryInvariantError, match="至少需要保留一条总结"):
        store.delete_summary(summary_id)
    with pytest.raises(DiaryInvariantError, match="至少需要保留一个 tag"):
        store.remove_summary_tag(summary_id, "窗边的光")
    with pytest.raises(DiaryInvariantError, match="只包含这个 tag"):
        store.delete_tag(group_id)
    with pytest.raises(DiaryValidationError, match="总结正文不能为空"):
        store.create_summary(day, "thought", "  ", ["窗边的光"])
    with pytest.raises(DiaryInvariantError, match="每条总结至少需要一个 tag"):
        store.create_summary(day, "thought", "有内容", [])


def test_unsealed_previews_cannot_be_confirmed(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 20)
    _sync_day(store, day, "今天的日记")
    summary_id = store.create_summary(day, "event", "预生成总结", ["预生成"])
    group_id = int(store.list_tags()[0]["id"])
    assert store.list_tags(sealed_only=True) == []
    assert store.pending_payload()["tags"][0]["sealed_use"] is False

    with pytest.raises(DiarySealedError, match="尚未封存"):
        store.confirm_summary(summary_id)
    with pytest.raises(DiarySealedError, match="尚未封存"):
        store.confirm_link(summary_id, "预生成")
    with pytest.raises(DiarySealedError, match="只出现在未封存日记中"):
        store.confirm_tag(group_id)
    with pytest.raises(DiarySealedError, match="尚未封存"):
        store.confirm_day(day)
    assert store.pending_counts() == {
        "summaries": 1,
        "tags": 1,
        "links": 1,
        "total": 3,
    }
    assert store.summaries(day)[0]["state"] == "pending"

    assert store.seal(day) is True
    assert [tag["id"] for tag in store.list_tags(sealed_only=True)] == [group_id]
    store.confirm_day(day)
    assert store.pending_count() == 0
    assert store.list_tags()[0]["state"] == "confirmed"


def test_tag_groups_keep_alias_history_and_merged_branches(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day_a = date(2026, 12, 18)
    day_b = date(2026, 12, 19)
    _sync_day(store, day_a, "跑步和风")
    _sync_day(store, day_b, "慢跑后的拉伸")
    store.create_summary(day_a, "event", "去跑步", [("运动", "event")])
    store.create_summary(day_b, "feeling", "慢跑后很轻", [("慢跑", "feeling")])

    by_name = {str(tag["name"]): tag for tag in store.list_tags()}
    assert set(by_name) == {"运动", "慢跑"}
    target_id = int(by_name["运动"]["id"])
    store.rename_tag(target_id, "锻炼")
    store.set_tag_category(target_id, "theme")
    source_id = int(by_name["慢跑"]["id"])
    store.merge_tags(source_id, target_id)

    tags_now = {str(tag["name"]): tag for tag in store.list_tags()}
    assert set(tags_now) == {"锻炼"}
    assert set(tags_now["锻炼"]["aliases"]) == {"运动", "慢跑"}
    history = store.tag_history(target_id)
    assert history["name"] == "锻炼"
    assert history["category"] == "theme"
    assert {alias["name"] for alias in history["aliases"]} == {"运动", "慢跑"}
    assert {child["name"] for child in history["children"]} == {"慢跑"}
    assert {"rename", "category"} <= {
        event["event_type"] for event in history["events"]
    }
    assert {item["day"] for item in history["timeline"]} == {day_a, day_b}


def test_search_returns_tags_and_summary_items_separately(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day_a = date(2026, 12, 18)
    day_b = date(2026, 12, 19)
    _sync_day(store, day_a, "傍晚在河边慢跑，风很轻")
    _sync_day(store, day_b, "整理旧信")
    store.create_summary(day_a, "event", "傍晚慢跑", ["运动"])
    store.create_summary(day_b, "thought", "整理旧信", ["旧信"])

    result = store.search("旧信")
    assert result["query"] == "旧信"
    assert [tag["name"] for tag in result["tags"]] == ["旧信"]
    assert result["tags"][0]["match"]["query"] == "旧信"
    summaries = result["summaries"]
    assert len(summaries) == 1
    assert summaries[0]["day"] == day_b
    assert summaries[0]["state"] == "pending"
    assert summaries[0]["match"]["summary"] is True
    assert summaries[0]["match"]["source"] is True

    tag_only = store.search("运动")
    assert [tag["name"] for tag in tag_only["tags"]] == ["运动"]
    assert tag_only["summaries"] == []
    with pytest.raises(DiaryValidationError, match="搜索词不能为空"):
        store.search("  ")


def test_tag_summary_versions_require_ten_confirmed_occurrences(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    start = date(2026, 11, 1)
    summary_ids: list[int] = []
    for offset in range(10):
        day = start + timedelta(days=offset)
        _sync_day(store, day, f"第 {offset} 天")
        summary_ids.append(
            store.create_summary(day, "event", f"事件 {offset}", ["运动"])
        )
        assert store.seal(day) is True
        store.confirm_day(day)

    group = store.list_tags()[0]
    group_id = int(group["id"])
    assert group["occurrence_count"] == 10
    version_id = store.record_tag_summary(group_id, "跑步主题总结", 10, 10)
    current = store.current_tag_summary(group_id)
    assert current is not None
    assert current["id"] == version_id
    history = store.tag_history(group_id)
    assert history["current_tag_summary"]["id"] == version_id
    assert [item["id"] for item in store.tag_summary_versions(group_id)] == [
        version_id
    ]

    store.set_summary_state(summary_ids[0], "pending")
    assert store.confirmed_occurrence_count(group_id) == 9
    assert store.current_tag_summary(group_id) is None
    hidden = store.current_tag_summary(group_id, include_hidden=True)
    assert hidden is not None
    assert hidden["id"] == version_id
    assert store.tag_history(group_id)["current_tag_summary"] is None


def test_body_rewrite_drops_preview_summaries_but_keeps_tags(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    path = _sync_day(store, day, "原来的正文")
    store.create_summary(day, "event", "旧的总结", ["窗边的光"])
    assert len(store.summaries(day)) == 1

    _write(path, "改写后的正文")
    store.sync_from_cache(day)
    assert store.summaries(day) == []
    assert store.generation_candidates() == []
    assert store.list_tags() == []
    assert [
        tag["name"] for tag in store.list_tags(include_unused=True)
    ] == ["窗边的光"]
    assert store.search("窗边")["tags"] == []
    assert len(store.search("窗边", include_unused=True)["tags"]) == 1
    assert store.pending_counts() == {
        "summaries": 0,
        "tags": 0,
        "links": 0,
        "total": 0,
    }
    assert store.pending_payload()["tags"] == []
    tables = _tables(store)
    assert "summary_revisions" not in tables
    assert "summary_revision_tags" not in tables
    assert store.seal(day) is True
    assert store.generation_candidates() == [day]


def test_summary_edits_and_deletes_do_not_retain_history(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    _sync_day(store, day, "写好的一篇日记")
    first_id = store.create_summary(day, "event", "第一条", ["跑步"])
    second_id = store.create_summary(day, "thought", "第二条", ["工作"])

    store.update_summary(first_id, body="第一条（改写）")
    store.delete_summary(second_id)
    assert {item["body"] for item in store.summaries(day)} == {"第一条（改写）"}
    assert not hasattr(store, "archived_summaries")
    tables = _tables(store)
    assert "summary_revisions" not in tables
    assert "summary_revision_tags" not in tables


def test_v1_database_migrates_summaries_tags_and_aliases(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    home.mkdir(parents=True)
    db_path = home / "diem.sqlite3"
    now = "2026-12-19T00:00:00+00:00"
    day_a = date(2026, 12, 18)
    day_b = date(2026, 12, 19)
    with sqlite3.connect(db_path) as connection:
        connection.executescript(_SCHEMA_V1)
        connection.execute("PRAGMA user_version = 1")
        connection.execute(
            "INSERT INTO entries"
            " (date, body, text, has_content, summary, summary_state, state,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, ?, 'open', ?, ?)",
            (
                day_a.isoformat(),
                b"legacy body",
                "旧正文",
                "旧总结",
                "confirmed",
                now,
                now,
            ),
        )
        connection.execute(
            "INSERT INTO entries"
            " (date, body, text, has_content, summary, summary_state, state,"
            "  created_at, updated_at)"
            " VALUES (?, ?, ?, 1, '', 'none', 'open', ?, ?)",
            (day_b.isoformat(), b"only tags", "只有标签", now, now),
        )
        tag_id = int(
            connection.execute(
                "INSERT INTO tags(name, created_at) VALUES (?, ?)", ("运动", now)
            ).lastrowid
        )
        connection.execute(
            "INSERT INTO tag_aliases(alias, tag_id, created_at) VALUES (?, ?, ?)",
            ("跑步", tag_id, now),
        )
        connection.execute(
            "INSERT INTO entry_tags"
            " (entry_date, tag_id, state, similarity, source, created_at)"
            " VALUES (?, ?, 'confirmed', 0.9, 'legacy', ?)",
            (day_a.isoformat(), tag_id, now),
        )
        connection.execute(
            "INSERT INTO entry_tags"
            " (entry_date, tag_id, state, similarity, source, created_at)"
            " VALUES (?, ?, 'pending', 0.5, 'legacy', ?)",
            (day_b.isoformat(), tag_id, now),
        )

    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    assert store.body_for(day_a) == b"legacy body"
    assert store.text_for(day_a) == "旧正文"
    assert store.summary_for(day_a) == ("旧总结", "confirmed")
    assert store.summary_for(day_b) == ("", "pending")
    groups = store.list_tags()
    assert len(groups) == 1
    group = groups[0]
    assert group["name"] == "运动"
    assert group["state"] == "confirmed"
    assert set(group["aliases"]) == {"跑步"}
    assert group["occurrence_count"] == 1
    assert store.generation_candidates() == []
    assert store.pending_counts() == {
        "summaries": 1,
        "tags": 0,
        "links": 1,
        "total": 2,
    }
    assert store.search("跑步")["tags"][0]["name"] == "运动"
    with sqlite3.connect(db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert "entry_tags" not in tables
    assert "tag_aliases" not in tables
    assert "summary_revisions" not in tables
    assert "summary_revision_tags" not in tables
    assert version == 3
    assert store.seal(day_b) is True
    assert store.generation_candidates() == [day_b]


def test_v2_database_drops_summary_archive(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    _sync_day(store, day, "已封存")
    assert store.seal(day) is True
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("CREATE TABLE summary_revisions (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE summary_revision_tags (id INTEGER PRIMARY KEY)"
        )
        connection.execute("PRAGMA user_version = 2")

    reopened = DiaryStore(home, legacy_dir=None)
    reopened.ensure_ready()
    tables = _tables(reopened)
    assert "summary_revisions" not in tables
    assert "summary_revision_tags" not in tables
    with sqlite3.connect(reopened.db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 3
    assert reopened.state_for(day) == "sealed"


def test_generation_is_opt_in_and_fills_missing_day_summary(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    _sync_day(store, day, "在窗边写日记")
    assert store.generation_candidates() == []
    assert store.seal(day) is True
    fake = FakeChatClient(
        [
            {
                "summaries": [
                    {
                        "kind": "event",
                        "body": "整理窗边日记",
                        "tags": [{"name": "窗边", "category": "theme"}],
                    }
                ]
            }
        ]
    )
    settings = AISettings.from_mapping(
        {"ai_enabled": True, "ai_model": "fake"},
        environ={"CATEGORY_DIEM_AI_API_KEY": "env-key"},
    )
    assert settings.api_key == "env-key"

    disabled = GenerationService(
        store,
        {"ai_enabled": False, "ai_model": "fake"},
        client=fake,
        environ={},
    )
    assert not disabled.available
    report = disabled.run_once()
    assert report["days"] == 0
    assert fake.calls == []

    service = GenerationService(store, settings, client=fake)
    report = service.run_once()
    assert report["days"] == 1
    assert report["summaries"] == 1
    summaries = store.summaries(day)
    assert len(summaries) == 1
    assert summaries[0]["body"] == "整理窗边日记"
    assert summaries[0]["state"] == "pending"
    assert [tag["name"] for tag in summaries[0]["tags"]] == ["窗边"]
    assert len(fake.calls) == 1


def test_generation_repairs_empty_summary_and_missing_tags(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    _sync_day(store, day, "一页旧日记")
    summary_id = store.create_summary(
        day, "event", "旧总结", [("窗边", "theme")]
    )
    now = "2026-12-19T00:00:00+00:00"
    with sqlite3.connect(home / "diem.sqlite3") as connection:
        connection.execute(
            "UPDATE summary_items SET body = '' WHERE id = ?", (summary_id,)
        )
        cursor = connection.execute(
            "INSERT INTO summary_items"
            " (entry_date, kind, body, state, source, created_at, updated_at)"
            " VALUES (?, 'thought', '只有正文', 'pending', 'legacy', ?, ?)",
            (day.isoformat(), now, now),
        )
        no_tag_id = int(cursor.lastrowid)
    assert store.generation_candidates() == []
    assert store.seal(day) is True
    assert store.generation_candidates() == [day]

    fake = FakeChatClient(
        [
            {
                "kind": "feeling",
                "body": "补全后的正文",
                "tags": [{"name": "窗边", "category": "theme"}],
            },
            {"tags": [{"name": "新标签", "category": "theme"}]},
        ]
    )
    service = GenerationService(
        store, AISettings(enabled=True, model="fake"), client=fake
    )
    assert service.generate_day(day) == 2
    repaired = store.summary_item(summary_id)
    assert repaired is not None
    assert repaired["body"] == "补全后的正文"
    assert repaired["kind"] == "feeling"
    assert [tag["name"] for tag in repaired["tags"]] == ["窗边"]
    tagged = store.summary_item(no_tag_id)
    assert tagged is not None
    assert [tag["name"] for tag in tagged["tags"]] == ["新标签"]
    assert store.generation_candidates() == []


def test_retidy_previews_replaces_open_days_only(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    open_day = date(2026, 12, 20)
    sealed_day = date(2026, 12, 19)
    _sync_day(store, open_day, "今天的内容")
    store.create_summary(open_day, "event", "旧预览", ["旧标签"])
    _sync_day(store, sealed_day, "昨天的内容")
    store.create_summary(sealed_day, "event", "封存总结", ["封存标签"])
    assert store.seal(sealed_day) is True
    assert store.generation_candidates() == []

    fake = FakeChatClient(
        [
            {
                "summaries": [
                    {
                        "kind": "feeling",
                        "body": "新预览",
                        "tags": [{"name": "新标签", "category": "theme"}],
                    }
                ]
            }
        ]
    )
    service = GenerationService(
        store, AISettings(enabled=True, model="fake"), client=fake
    )
    report = service.retidy_previews()
    assert report == {
        "days": 1,
        "summaries": 1,
        "skipped": 0,
        "errors": [],
    }
    assert [item["body"] for item in store.summaries(open_day)] == ["新预览"]
    assert [item["body"] for item in store.summaries(sealed_day)] == ["封存总结"]
    assert {tag["name"] for tag in store.list_tags(include_unused=True)} == {
        "新标签",
        "封存标签",
    }
    assert len(fake.calls) == 1


def test_generation_checks_and_versions_tag_summaries(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    start = date(2026, 11, 1)

    def add_days(first: int) -> None:
        for offset in range(first, first + 10):
            day = start + timedelta(days=offset)
            _sync_day(store, day, f"第 {offset} 天")
            store.create_summary(day, "event", f"事件 {offset}", ["运动"])
            assert store.seal(day) is True
            store.confirm_day(day)

    add_days(0)
    group_id = int(store.list_tags()[0]["id"])
    candidates = store.tag_summary_candidates()
    assert len(candidates) == 1
    assert candidates[0]["reason"] == "initial"
    fake = FakeChatClient(
        [
            {"body": "第一版主题总结"},
            {"update": False},
            {"update": True, "body": "第二版主题总结"},
        ]
    )
    service = GenerationService(
        store, AISettings(enabled=True, model="fake"), client=fake
    )
    report = service.run_once()
    assert report["tag_versions"] == 1
    versions = store.tag_summary_versions(group_id)
    assert len(versions) == 1
    assert len(store.tag_summary_sources(int(versions[0]["id"]))) == 10
    assert store.tag_summary_candidates() == []

    add_days(10)
    candidates = store.tag_summary_candidates()
    assert [item["reason"] for item in candidates] == ["increment"]
    assert int(candidates[0]["confirmed_count"]) == 20
    report = service.run_once()
    assert report["tag_checks"] == 1
    assert report["tag_versions"] == 0
    assert len(store.tag_summary_versions(group_id)) == 1
    assert store.tag_summary_candidates() == []

    add_days(20)
    report = service.run_once()
    assert report["tag_versions"] == 1
    versions = store.tag_summary_versions(group_id)
    assert len(versions) == 2
    current = store.current_tag_summary(group_id)
    assert current is not None
    assert current["body"] == "第二版主题总结"
    assert len(store.tag_summary_sources(int(current["id"]))) == 30
    assert store.tag_summary_candidates() == []


def test_generation_rebuilds_stale_tag_summary_snapshot(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    start = date(2026, 11, 1)
    for offset in range(10):
        day = start + timedelta(days=offset)
        _sync_day(store, day, f"第 {offset} 天")
        store.create_summary(day, "event", f"事件 {offset}", ["运动"])
        assert store.seal(day) is True
        store.confirm_day(day)
    group_id = int(store.list_tags()[0]["id"])
    source_ids = store.confirmed_summary_ids(group_id)
    store.record_tag_summary(
        group_id, "初始总结", 10, 10, source_summary_ids=source_ids
    )
    assert store.tag_summary_candidates() == []

    first_day = start
    first = store.summaries(first_day)[0]
    store.update_summary(int(first["id"]), body="改写后的总结")
    store.confirm_day(first_day)
    candidates = store.tag_summary_candidates()
    assert [item["reason"] for item in candidates] == ["rebuild"]


def test_generation_reports_unusable_responses(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    day = date(2026, 12, 18)
    _sync_day(store, day, "整理一下今天的事情")
    assert store.seal(day) is True
    fake = FakeChatClient(
        [{"summaries": [{"kind": "event", "body": "", "tags": ["跑步"]}]}]
    )
    service = GenerationService(
        store, AISettings(enabled=True, model="fake"), client=fake
    )
    report = service.run_once()
    assert report["skipped"] == 1
    assert report["errors"] == ["AI 未返回总结条目"]
    assert report["days"] == 0
    assert store.summaries(day) == []


def test_ai_merge_suggestions_require_confirmation(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    running = store.create_tag("跑步", "event")
    jogging = store.create_tag("晨跑", "event")
    day = date(2026, 12, 18)
    _sync_day(store, day, "晨跑和跑步")
    store.create_summary(day, "event", "运动", ["跑步", "晨跑"])
    assert store.seal(day) is True
    fake = FakeChatClient(
        [
            {
                "merges": [
                    {
                        "source_group_id": jogging,
                        "target_group_id": running,
                        "reason": "同一项运动",
                    }
                ]
            }
        ]
    )
    service = GenerationService(
        store, AISettings(enabled=True, model="fake"), client=fake
    )
    report = service.run_once()
    assert report["merge_suggestions"] == 1
    pending = store.tag_merge_suggestions()
    assert len(pending) == 1
    assert {
        pending[0]["source_name"],
        pending[0]["target_name"],
    } == {"跑步", "晨跑"}
    assert store.tag_group(jogging) is not None
    assert len(fake.calls) == 1

    # The stable tag list is fingerprinted: a later background run must not
    # ask the model for the same suggestions again.
    report = service.run_once()
    assert report["merge_suggestions"] == 0
    assert len(fake.calls) == 1

    assert store.resolve_tag_merge_suggestion(
        int(pending[0]["id"]), accept=True
    )
    assert store.tag_group(jogging) is None
    assert store.tag_group(running) is not None
    assert store.tag_merge_suggestions() == []


def test_manual_merge_dismisses_pending_ai_suggestion(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    source = store.create_tag("跑步", "event")
    target = store.create_tag("晨跑", "event")
    suggestion_id = store.add_tag_merge_suggestion(
        source, target, "同一项运动", source="ai"
    )
    assert suggestion_id is not None
    assert store.tag_merge_suggestions() == []
    assert len(store.tag_merge_suggestions(include_unused=True)) == 1
    store.merge_tags(source, target)
    assert store.tag_group(source) is None
    assert store.tag_group(target) is not None
    with sqlite3.connect(home / "diem.sqlite3") as connection:
        row = connection.execute(
            "SELECT state FROM tag_merge_suggestions WHERE id = ?",
            (suggestion_id,),
        ).fetchone()
    assert row is not None
    assert row[0] == "dismissed"


def test_openai_compatible_client_posts_chat_completion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    class Response:
        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def read(self) -> bytes:
            return json.dumps(
                {"choices": [{"message": {"content": '{"tags": []}'}}]}
            ).encode("utf-8")

    def fake_urlopen(request: Any, timeout: float) -> Response:
        seen["url"] = request.full_url
        seen["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        seen["payload"] = json.loads(request.data.decode("utf-8"))
        seen["timeout"] = timeout
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    settings = AISettings(
        enabled=True,
        base_url="http://example.test/v1/",
        model="demo",
        api_key="secret",
    )
    client = OpenAICompatibleClient(settings)
    assert client.complete_json("system", "user") == {"tags": []}
    assert seen["url"] == "http://example.test/v1/chat/completions"
    assert seen["headers"]["authorization"] == "Bearer secret"
    payload = seen["payload"]
    assert isinstance(payload, dict)
    assert payload["model"] == "demo"
    assert payload["messages"][0]["role"] == "system"
    assert payload["messages"][1]["content"] == "user"
    assert payload["reasoning_effort"] == "none"
    assert seen["timeout"] == 60.0


def test_openai_compatible_client_retries_without_reasoning_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payloads: list[dict[str, Any]] = []

    class Response:
        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *args: object) -> bool:
            return False

        def read(self) -> bytes:
            return json.dumps(
                {"choices": [{"message": {"content": '{"tags": []}'}}]}
            ).encode("utf-8")

    def fake_urlopen(request: Any, timeout: float) -> Response:
        payload = json.loads(request.data.decode("utf-8"))
        payloads.append(payload)
        if len(payloads) == 1:
            raise urllib.error.HTTPError(
                request.full_url, 400, "Bad Request", None, None
            )
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    client = OpenAICompatibleClient(
        AISettings(
            enabled=True,
            base_url="http://example.test/v1",
            model="demo",
        )
    )
    assert client.complete_json("system", "user") == {"tags": []}
    assert payloads[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in payloads[1]


def test_calendar_events_crud_validation_and_persistence(tmp_path: Path) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    day = date(2026, 12, 19)
    all_day = store.add_calendar_event(day, "体检")
    timed = store.add_calendar_event(
        day,
        "跑步",
        start_time="9:05",
        end_time="10:00",
        note="公园",
    )

    events = store.calendar_events(day)
    assert [event["title"] for event in events] == ["体检", "跑步"]
    assert events[0]["start_time"] == ""
    assert events[0]["note"] == ""
    assert events[1]["start_time"] == "09:05"
    assert events[1]["end_time"] == "10:00"
    assert events[1]["note"] == "公园"
    assert store.calendar_events(day + timedelta(days=1)) == []
    assert store.calendar_event_dates(
        date(2026, 12, 1), date(2026, 12, 31)
    ) == {day}
    assert store.calendar_event_dates(
        date(2026, 12, 20), date(2026, 12, 31)
    ) == set()

    store.update_calendar_event(
        all_day,
        title="体检改期",
        start_time="08:00",
        end_time="09:00",
        note="带病历",
    )
    store.update_calendar_event(
        timed,
        title="夜跑",
        start_time="20:30",
        end_time="",
        note="",
    )
    events = store.calendar_events(day)
    assert [event["title"] for event in events] == ["体检改期", "夜跑"]
    assert events[0]["end_time"] == "09:00"
    assert events[0]["note"] == "带病历"
    assert events[1]["end_time"] == ""

    with pytest.raises(DiaryValidationError, match="事件标题不能为空"):
        store.add_calendar_event(day, "   ")
    with pytest.raises(DiaryValidationError, match="填写结束时间时也需要填写开始时间"):
        store.add_calendar_event(day, "只有结束", end_time="10:00")
    with pytest.raises(DiaryValidationError, match="结束时间不能早于开始时间"):
        store.add_calendar_event(day, "倒序", start_time="10:00", end_time="09:00")
    with pytest.raises(DiaryValidationError, match="时间格式应为 HH:MM"):
        store.add_calendar_event(day, "格式", start_time="25:00")
    with pytest.raises(DiaryValidationError, match="事件不存在"):
        store.update_calendar_event(99999, title="不存在")
    with pytest.raises(DiaryValidationError, match="事件不存在"):
        store.delete_calendar_event(99999)

    reopened = DiaryStore(home, legacy_dir=None)
    assert [event["title"] for event in reopened.calendar_events(day)] == [
        "体检改期",
        "夜跑",
    ]
    reopened.delete_calendar_event(all_day)
    assert [event["title"] for event in reopened.calendar_events(day)] == ["夜跑"]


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
    assert loaded[0].page_ids == ("diem.diary", "diem.settings")
    assert not loaded[0].command_ids
