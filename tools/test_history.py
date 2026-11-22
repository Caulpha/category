"""历史快照与草稿的独立测试；不依赖数据库或 GUI。"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from category_app.history import HistoryStore  # noqa: E402


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        store = HistoryStore(base / "history")
        path = base / "a.md"
        now = 1_000_000
        for index in range(5):
            assert store.snapshot(
                path, f"v{index}", now=now + index, max_versions=3, max_days=2
            )
        versions = store.versions(path)
        assert len(versions) == 3
        assert store.read(path, versions[0]["hash"]) == b"v4"
        assert store.read(path, versions[-1]["hash"]) == b"v2"
        assert not store.snapshot(
            path, "v4", now=now + 10, max_versions=3, max_days=2
        )

        old = base / "old.md"
        store.snapshot(old, "old", now=now, max_versions=10, max_days=7)
        store.prune(old, max_versions=10, max_days=2, now=now + 30 * 86400)
        assert len(store.versions(old)) == 1  # 最新一份永不因年龄删除

        store.prune_all(max_versions=3, max_days=2, now=now + 10)
        assert len(store.versions(path)) == 3
        assert len(store.versions(old)) == 1

        store.save_draft(path, "draft 中文", now=now)
        raw, meta = store.load_draft(path)
        assert raw.decode() == "draft 中文"
        assert meta["size"] == len(raw)
        store.clear_draft(path)
        assert store.load_draft(path) is None

        store.clear()
        assert store.versions(path) == []

    print("history ok")


if __name__ == "__main__":
    main()
