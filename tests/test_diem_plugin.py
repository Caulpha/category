from __future__ import annotations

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
from category_diem.dates import month_grid, shift_month, weekday_name  # noqa: E402
from category_diem.store import DiaryStore, default_home  # noqa: E402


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


def test_store_creates_today_and_ignores_empty_diaries(tmp_path: Path) -> None:
    store = DiaryStore(tmp_path / "diem", legacy_dir=None)
    store.ensure_ready()
    today = date(2026, 12, 20)
    path = store.ensure_day(today)
    assert path == tmp_path / "diem" / "2026-12-20.multae"
    reader = MultaeReader(path)
    try:
        assert len(reader.packets) == 0
    finally:
        reader.close()
    assert store.nonempty_dates() == set()
    assert store.history_dates(today) == []


def test_store_counts_text_and_media_but_not_whitespace(
    tmp_path: Path,
) -> None:
    home = tmp_path / "diem"
    store = DiaryStore(home, legacy_dir=None)
    store.ensure_ready()
    _write(home / "2026-12-18.multae", "  \n")
    _write(home / "2026-12-19.multae", "昨天")
    _write(
        home / "2026-12-17.multae",
        "  \n",
        media=(MediaItem(data=b"image", mime="image/png"),),
        include_orphans=True,
    )
    (home / "2026-12-16.multae").write_bytes(b"broken")
    assert store.is_day_nonempty(date(2026, 12, 18)) is False
    assert store.is_day_nonempty(date(2026, 12, 19)) is True
    assert store.nonempty_dates() == {date(2026, 12, 17), date(2026, 12, 19)}
    assert store.history_dates(date(2026, 12, 20)) == [
        date(2026, 12, 19),
        date(2026, 12, 17),
    ]


def test_legacy_per_diaries_import_once_and_keep_old_files(tmp_path: Path) -> None:
    legacy = tmp_path / "per" / "diary"
    home = tmp_path / "diem"
    legacy.mkdir(parents=True)
    (legacy / "2026-12-18.md").write_text("# 旧日记\n\n内容\n", encoding="utf-8")
    existing = home / "2026-12-19.multae"
    home.mkdir(parents=True)
    _write(existing, "Diem 已存在")
    legacy_second = tmp_path / "per" / "diary" / "2026-12-19.md"
    legacy_second.write_text("per 旧版本", encoding="utf-8")

    store = DiaryStore(home, legacy_dir=legacy)
    store.ensure_ready()
    assert store.import_marker.is_file()
    imported = MultaeReader(home / "2026-12-18.multae")
    try:
        text = imported.read_packet(imported.packets[0].packet_id).decode("utf-8")
        assert "旧日记" in text
    finally:
        imported.close()
    untouched = MultaeReader(existing)
    try:
        text = untouched.read_packet(untouched.packets[0].packet_id).decode("utf-8")
        assert "Diem" in text
    finally:
        untouched.close()
    assert (legacy / "2026-12-18.md").exists()

    later = legacy / "2026-12-20.md"
    later.write_text("后来才出现的旧文件", encoding="utf-8")
    DiaryStore(home, legacy_dir=legacy).ensure_ready()
    assert not (home / "2026-12-20.multae").exists()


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
    assert (store.home / "2026-12-18.multae").is_file()
    assert store.history_dates(date(2026, 12, 19)) == [date(2026, 12, 18)]
    assert (legacy / "2026-12-18.md").exists()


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
