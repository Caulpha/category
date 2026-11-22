#!/usr/bin/env python3
"""Command-line access to ``.multae`` containers.

Examples::

    python tools/multae_cli.py list book.multae
    python tools/multae_cli.py extract book.multae 2 /tmp/cover.jpg
    python tools/multae_cli.py verify book.multae
    python tools/multae_cli.py replace book.multae 1 new.md
    python tools/multae_cli.py append book.multae photo.jpg --role cover
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from category_app.multae import (  # noqa: E402
    DEFAULT_ROLE,
    MultaeError,
    MultaeReader,
    append_packet,
    replace_packet,
)


def _guess_mime(path: Path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def cmd_list(args: argparse.Namespace) -> int:
    with MultaeReader(args.file) as reader:
        rows = reader.summary()
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
            return 0
        print(
            f"{'id':>4}  {'format':<28} {'role':<14} {'bytes':>10}  flags  crc32"
        )
        for row in rows:
            print(
                f"{row['id']:>4}  {row['format']:<28} {row['role']:<14} "
                f"{row['length']:>10}  {row['flags']:>5}  0x{row['crc32']:08x}"
            )
        return 0


def cmd_extract(args: argparse.Namespace) -> int:
    with MultaeReader(args.file) as reader:
        data = reader.read_packet(args.packet)
    destination = Path(args.output)
    destination.write_bytes(data)
    print(f"wrote {len(data)} bytes to {destination}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    with MultaeReader(args.file) as reader:
        count = reader.verify()
    print(f"ok: {count} packet(s)")
    return 0


def cmd_replace(args: argparse.Namespace) -> int:
    replace_packet(
        args.file,
        args.packet,
        source=args.source,
        format=args.mime,
        role=args.role,
        flags=args.flags,
    )
    print(f"replaced packet {args.packet}")
    return 0


def cmd_append(args: argparse.Namespace) -> int:
    mime = args.mime or _guess_mime(Path(args.source))
    append_packet(
        args.file,
        source=args.source,
        format=mime,
        role=args.role or DEFAULT_ROLE,
    )
    print(f"appended {args.source} as {mime}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", help="list packet metadata")
    p.add_argument("file")
    p.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("extract", help="write one packet payload to a file")
    p.add_argument("file")
    p.add_argument("packet", type=int)
    p.add_argument("output")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("verify", help="check every packet CRC")
    p.add_argument("file")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("replace", help="replace one packet in place")
    p.add_argument("file")
    p.add_argument("packet", type=int)
    p.add_argument("source")
    p.add_argument("--mime", help="new MIME type (default: keep current)")
    p.add_argument("--role", help="new role (default: keep current)")
    p.add_argument("--flags", type=int, help="new flags (default: keep current)")
    p.set_defaults(func=cmd_replace)

    p = sub.add_parser("append", help="append a new packet")
    p.add_argument("file")
    p.add_argument("source")
    p.add_argument("--mime", help="MIME type (default: guess from filename)")
    p.add_argument("--role", default=DEFAULT_ROLE)
    p.set_defaults(func=cmd_append)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (MultaeError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
