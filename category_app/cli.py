"""Console entry point for the legacy GTK interface and environment checks."""

from __future__ import annotations

import argparse
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="category-gtk",
        description="单机知识库的旧版 GTK 界面：文件、标签与关系",
    )
    parser.add_argument("--doctor", action="store_true", help="检查 GTK、数据库、迁移和备份工具")
    parser.add_argument("--version", action="version", version=f"category-gtk {__version__}")
    parsed, rest = parser.parse_known_args(args)
    if parsed.doctor:
        from .doctor import main as doctor_main

        return doctor_main()

    # The GTK entry point still owns the application flags (--selftest,
    # --editor, ...), so replay unknown arguments through sys.argv.
    sys.argv = [sys.argv[0], *rest]
    from .app import main as app_main

    return app_main()


if __name__ == "__main__":
    raise SystemExit(main())
