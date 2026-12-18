#!/usr/bin/env python3
"""Create a local category backup.

The backup directory contains a PostgreSQL custom-format dump, the managed
file root, file history, semantic vectors, plugin SQLite databases, and a
manifest.  It does not include the application config or installed plugin
code.

Examples::

    python tools/local_backup.py
    python tools/local_backup.py --output /media/usb/category-backups
    python tools/local_backup.py --no-history --no-vectors --no-plugins
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from category_app import backup, db  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="创建 category 本地备份")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path.home() / "category-backups",
        help="备份保存的父目录（默认 ~/category-backups）",
    )
    parser.add_argument("--dsn", default=None, help="PostgreSQL DSN（默认 CATEGORY_DSN）")
    parser.add_argument("--no-history", action="store_true", help="不包含文件历史")
    parser.add_argument("--no-vectors", action="store_true", help="不包含语义向量")
    parser.add_argument("--no-plugins", action="store_true", help="不包含插件数据库")
    args = parser.parse_args(argv)

    try:
        result = backup.create_backup(
            args.output,
            dsn=args.dsn or db.dsn(),
            include_history=not args.no_history,
            include_vectors=not args.no_vectors,
            include_plugins=not args.no_plugins,
        )
    except backup.BackupError as exc:
        print(f"备份失败：{exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"备份失败：{exc}", file=sys.stderr)
        return 1

    print(f"备份完成：{result.path}")
    print(
        f"文件 {result.file_count} 个，历史 {result.history_count} 个，"
        f"向量 {result.vector_count} 个，插件数据库 {result.plugin_count} 个，"
        f"共 {result.total_bytes / 1024 / 1024:.1f} MiB"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
