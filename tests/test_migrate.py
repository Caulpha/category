from __future__ import annotations

from pathlib import Path

import pytest

from category_app.migrate import MigrationError, discover


def test_discover_sorts_and_checksums(tmp_path: Path) -> None:
    (tmp_path / "002_second.sql").write_text("select 2;\n", encoding="utf-8")
    (tmp_path / "001_first.sql").write_text("select 1;\n", encoding="utf-8")
    found = discover(tmp_path)
    assert [item.version for item in found] == ["001", "002"]
    assert all(len(item.checksum) == 64 for item in found)


def test_discover_rejects_duplicate_versions(tmp_path: Path) -> None:
    (tmp_path / "001_a.sql").write_text("select 1;\n", encoding="utf-8")
    (tmp_path / "001_b.sql").write_text("select 2;\n", encoding="utf-8")
    with pytest.raises(MigrationError, match="重复的迁移版本"):
        discover(tmp_path)


def test_discover_rejects_empty_directory(tmp_path: Path) -> None:
    with pytest.raises(MigrationError, match="没有迁移文件"):
        discover(tmp_path)
