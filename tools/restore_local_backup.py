#!/usr/bin/env python3
"""Restore a category local backup.

The application must be stopped first.  By default this creates a safety
backup of the current library before touching anything.  Use --yes to
confirm the destructive restore.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from category_app import backup, db  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从本地备份恢复 category 知识库")
    parser.add_argument("backup", type=Path, help="category-backup-* 目录")
    parser.add_argument("--yes", action="store_true", help="确认覆盖当前知识库")
    parser.add_argument("--dsn", default=None, help="PostgreSQL DSN（默认 CATEGORY_DSN）")
    parser.add_argument("--no-safety-backup", action="store_true", help="跳过恢复前的安全备份")
    parser.add_argument("--no-database", action="store_true", help="不恢复数据库")
    parser.add_argument("--no-files", action="store_true", help="不恢复受管文件")
    parser.add_argument("--no-history", action="store_true", help="不恢复文件历史")
    parser.add_argument("--no-vectors", action="store_true", help="不恢复语义向量")
    parser.add_argument("--no-plugins", action="store_true", help="不恢复插件数据库")
    args = parser.parse_args(argv)

    if not args.yes:
        print("恢复会覆盖当前数据库和文件；确认后加 --yes 再运行。", file=sys.stderr)
        return 2

    try:
        backup.verify_backup(args.backup)
    except backup.BackupError as exc:
        print(f"备份校验失败：{exc}", file=sys.stderr)
        return 1

    if not args.no_safety_backup:
        try:
            safety = backup.create_backup(Path.home() / "category-backups", dsn=args.dsn)
        except Exception as exc:
            print(f"恢复前安全备份失败，已中止：{exc}", file=sys.stderr)
            return 1
        print(f"安全备份：{safety.path}")

    try:
        result = backup.restore_backup(
            args.backup,
            dsn=args.dsn,
            restore_database=not args.no_database,
            restore_files=not args.no_files,
            restore_history=not args.no_history,
            restore_vectors=not args.no_vectors,
            restore_plugins=not args.no_plugins,
        )
    except Exception as exc:
        print(f"恢复失败：{exc}", file=sys.stderr)
        return 1

    print(f"恢复完成：{result.path}")
    print(
        "已恢复："
        + "，".join(
            name
            for name, enabled in (
                ("数据库", result.database_restored),
                ("文件", result.files_restored),
                ("历史", result.history_restored),
                ("向量", result.vectors_restored),
                ("插件数据库", result.plugins_restored),
            )
            if enabled
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
