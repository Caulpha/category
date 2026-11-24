"""Command-line surface for the standalone multae package."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import (
    MultaeError,
    MultaeReader,
    append_packet,
    delete_packet,
    replace_packet,
)


def _reader(path: Path) -> MultaeReader:
    return MultaeReader(path)


def cmd_list(args: argparse.Namespace) -> int:
    with _reader(Path(args.path)) as reader:
        print(f"version={reader.version} packets={len(reader.packets)}")
        for packet in reader.packets:
            print(
                f"{packet.packet_id:4d} {reader.format_of(packet):24s} "
                f"{reader.role_of(packet):12s} {packet.length:10d} {packet.crc32:08x}"
            )
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    with _reader(Path(args.path)) as reader:
        count = reader.verify()
    print(f"ok: {count} packet(s)")
    return 0


def cmd_extract(args: argparse.Namespace) -> int:
    out = Path(args.output)
    with _reader(Path(args.path)) as reader:
        if args.packet is None:
            out.mkdir(parents=True, exist_ok=True)
            for packet in reader.packets:
                target = out / f"packet-{packet.packet_id:04d}.bin"
                target.write_bytes(reader.read_packet(packet.packet_id))
                print(target)
        else:
            out.write_bytes(reader.read_packet(args.packet))
            print(out)
    return 0


def cmd_text(args: argparse.Namespace) -> int:
    with _reader(Path(args.path)) as reader:
        text = "".join(
            reader.read_packet(p.packet_id).decode("utf-8", "replace")
            for p in reader.packets
            if reader.format_of(p).startswith("text/")
        )
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


def cmd_replace(args: argparse.Namespace) -> int:
    data = Path(args.input).read_bytes()
    replace_packet(args.path, args.packet, data=data, format=args.format, role=args.role)
    print(f"replaced packet {args.packet}")
    return 0


def cmd_append(args: argparse.Namespace) -> int:
    data = Path(args.input).read_bytes()
    append_packet(args.path, data=data, format=args.format, role=args.role)
    print("appended packet")
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    delete_packet(args.path, args.packet)
    print(f"deleted packet {args.packet}")
    return 0


def cmd_json(args: argparse.Namespace) -> int:
    with _reader(Path(args.path)) as reader:
        data = {
            "version": reader.version,
            "packets": [
                {
                    "packet_id": p.packet_id,
                    "format": reader.format_of(p),
                    "role": reader.role_of(p),
                    "length": p.length,
                    "crc32": f"{p.crc32:08x}",
                }
                for p in reader.packets
            ],
        }
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="multae", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("list", help="list packets")
    p.add_argument("path")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("verify", help="verify all CRCs")
    p.add_argument("path")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("extract", help="extract one packet or all packets")
    p.add_argument("path")
    p.add_argument("output")
    p.add_argument("--packet", type=int)
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("text", help="concatenate text packets")
    p.add_argument("path")
    p.add_argument("--output")
    p.set_defaults(func=cmd_text)

    p = sub.add_parser("replace", help="replace a packet from a file")
    p.add_argument("path")
    p.add_argument("packet", type=int)
    p.add_argument("input")
    p.add_argument("--format", default="application/octet-stream")
    p.add_argument("--role", default="attachment")
    p.set_defaults(func=cmd_replace)

    p = sub.add_parser("append", help="append a packet from a file")
    p.add_argument("path")
    p.add_argument("input")
    p.add_argument("--format", default="application/octet-stream")
    p.add_argument("--role", default="attachment")
    p.set_defaults(func=cmd_append)

    p = sub.add_parser("delete", help="delete a packet")
    p.add_argument("path")
    p.add_argument("packet", type=int)
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("json", help="machine-readable packet list")
    p.add_argument("path")
    p.set_defaults(func=cmd_json)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (MultaeError, OSError, ValueError) as exc:
        print(f"multae: {exc}", file=sys.stderr)
        return 1
