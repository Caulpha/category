#!/usr/bin/env python3
"""Tests for the standalone .multae v0 reader/writer."""

from __future__ import annotations

import io
import json
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import multae as standalone  # noqa: E402

from category_app.markdown_render import BodyCache, render_body, split_blocks  # noqa: E402
from category_app.multae import (  # noqa: E402
    HEADER_CRC_OFFSET,
    HEADER_SIZE,
    HEADER_STRUCT,
    MAGIC,
    MultaeChecksumError,
    MultaeFormatError,
    MultaeNotFoundError,
    MultaeReader,
    NewPacket,
    PACKET_STRUCT,
    _header_crc,
    append_packet,
    delete_packet,
    replace_packet,
    write_multae,
)


def _header(raw: bytes) -> tuple:
    return HEADER_STRUCT.unpack(raw[:HEADER_SIZE])


def _repair_header_crc(raw: bytes) -> bytes:
    header = raw[:HEADER_SIZE]
    payload_offset = _header(raw)[10]
    tables = raw[HEADER_SIZE:payload_offset]
    crc = _header_crc(header, tables)
    data = bytearray(raw)
    struct.pack_into("<I", data, HEADER_CRC_OFFSET, crc)
    return bytes(data)


def _packet_entry_offset(raw: bytes, index: int) -> int:
    packet_offset = _header(raw)[9]
    return packet_offset + index * PACKET_STRUCT.size


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    path = tmp / "book.multae"
    text = b"# hello\n\nworld\n"
    image = b"\x89PNG\r\n\x1a\nfake-image"
    empty = b""
    future = b"future-payload"
    packets = [
        NewPacket(data=text, format="text/markdown", role="body", packet_id=10),
        NewPacket(data=image, format="image/png", role="cover"),
        NewPacket(data=empty, format="text/plain", role="attachment", packet_id=7),
        NewPacket(
            data=future,
            format="application/x-future",
            role="custom-role",
        ),
    ]
    write_multae(path, packets)

    raw = path.read_bytes()
    header = _header(raw)
    assert raw[:8] == MAGIC, raw[:8]
    assert header[1] == 1, header
    assert header[3] == HEADER_SIZE
    assert header[4] == 4
    assert header[5] == 4  # body, cover, attachment, custom-role
    assert header[6] == 4
    assert header[7] == HEADER_SIZE
    assert header[10] <= len(raw)

    with MultaeReader(path) as reader:
        assert len(reader) == 4
        assert [p.packet_id for p in reader.packets] == [10, 1, 7, 2]
        assert reader.read_packet(10) == text
        assert reader.read_packet(1) == image
        assert reader.read_packet(7) == empty
        assert reader.read_packet(2) == future
        assert reader.format_of(10) == "text/markdown"
        assert reader.role_of(10) == "body"
        assert reader.role_of(2) == "custom-role"
        assert "application/x-future" in reader.formats.values()
        assert reader.verify() == 4
        assert reader.summary()[2]["role"] == "attachment"

    # streaming reads and empty containers
    with MultaeReader(path) as reader:
        chunks = list(reader.iter_packet(10, chunk_size=3))
        assert b"".join(chunks) == text, chunks
        sink = io.BytesIO()
        assert reader.copy_packet(1, sink) == len(image)
        assert sink.getvalue() == image

    empty_path = tmp / "empty.multae"
    write_multae(empty_path, [])
    with MultaeReader(empty_path) as reader:
        assert len(reader) == 0
        assert reader.verify() == 0
        assert reader.summary() == []

    # source paths are streamed and do not have to be loaded by the caller
    source = tmp / "large.bin"
    large = b"0123456789abcdef" * 1000
    source.write_bytes(large)
    source_path = tmp / "source.multae"
    write_multae(
        source_path,
        [NewPacket(source=source, format="application/octet-stream", role="attachment")],
    )
    with MultaeReader(source_path) as reader:
        assert reader.read_packet(1) == large
        assert reader.formats[reader.packets[0].format_id] == "application/octet-stream"

    # extraction, replacement and append preserve order and ids
    out = tmp / "out.bin"
    with MultaeReader(path) as reader:
        reader.extract(1, out)
    assert out.read_bytes() == image

    replacement = b"GIF89a-new"
    replace_packet(path, 1, data=replacement, format="image/gif", role="diagram")
    with MultaeReader(path) as reader:
        assert [p.packet_id for p in reader.packets] == [10, 1, 7, 2]
        assert reader.read_packet(1) == replacement
        assert reader.format_of(1) == "image/gif"
        assert reader.role_of(1) == "diagram"
        assert reader.read_packet(10) == text

    append_packet(path, data=b"audio", format="audio/mpeg", role="transcript")
    with MultaeReader(path) as reader:
        assert [p.packet_id for p in reader.packets] == [10, 1, 7, 2, 3]
        assert reader.read_packet(3) == b"audio"
        assert reader.role_of(3) == "transcript"

    deleted = tmp / "deleted.multae"
    deleted.write_bytes(path.read_bytes())
    delete_packet(deleted, 1)
    with MultaeReader(deleted) as reader:
        assert [p.packet_id for p in reader.packets] == [10, 7, 2, 3]
        assert 1 not in {p.packet_id for p in reader.packets}

    # unknown packet is a clean error
    with MultaeReader(path) as reader:
        try:
            reader.read_packet(999)
        except MultaeNotFoundError:
            pass
        else:
            raise AssertionError("missing packet should fail")

    # payload corruption is detected by verify()
    corrupt = tmp / "corrupt.multae"
    data = bytearray(path.read_bytes())
    first_payload = _header(data)[10]
    data[first_payload] ^= 1
    corrupt.write_bytes(data)
    with MultaeReader(corrupt) as reader:
        try:
            reader.verify()
        except MultaeChecksumError:
            pass
        else:
            raise AssertionError("corrupt payload should fail")

    # header checksum corruption is detected at open time
    bad_header = tmp / "bad-header.multae"
    data = bytearray(path.read_bytes())
    data[HEADER_CRC_OFFSET] ^= 1
    bad_header.write_bytes(data)
    try:
        MultaeReader(bad_header)
    except MultaeChecksumError:
        pass
    else:
        raise AssertionError("bad header crc should fail")

    # truncated payload / out of bounds
    truncated = tmp / "truncated.multae"
    truncated.write_bytes(path.read_bytes()[:-1])
    try:
        MultaeReader(truncated)
    except MultaeFormatError:
        pass
    else:
        raise AssertionError("truncated file should fail")

    # an offset pointing into metadata is invalid even with a repaired header crc
    bad_offset = tmp / "bad-offset.multae"
    data = bytearray(path.read_bytes())
    entry = _packet_entry_offset(data, 0)
    struct.pack_into("<Q", data, entry + 4, 0)
    bad_offset.write_bytes(_repair_header_crc(data))
    try:
        MultaeReader(bad_offset)
    except MultaeFormatError:
        pass
    else:
        raise AssertionError("offset into metadata should fail")

    # duplicate packet ids are invalid
    duplicate = tmp / "duplicate.multae"
    data = bytearray(path.read_bytes())
    first = _packet_entry_offset(data, 0)
    second = _packet_entry_offset(data, 1)
    first_id = struct.unpack_from("<I", data, first)[0]
    struct.pack_into("<I", data, second, first_id)
    duplicate.write_bytes(_repair_header_crc(data))
    try:
        MultaeReader(duplicate)
    except MultaeFormatError:
        pass
    else:
        raise AssertionError("duplicate id should fail")

    # overlapping non-empty packets are invalid
    overlap = tmp / "overlap.multae"
    data = bytearray(path.read_bytes())
    first = _packet_entry_offset(data, 0)
    second = _packet_entry_offset(data, 1)
    first_offset, first_length = struct.unpack_from("<QQ", data, first + 4)
    struct.pack_into("<Q", data, second + 4, first_offset + max(1, first_length - 1))
    overlap.write_bytes(_repair_header_crc(data))
    try:
        MultaeReader(overlap)
    except MultaeFormatError:
        pass
    else:
        raise AssertionError("overlap should fail")

    # invalid format reference
    bad_format = tmp / "bad-format.multae"
    data = bytearray(path.read_bytes())
    entry = _packet_entry_offset(data, 0)
    struct.pack_into("<H", data, entry + 20, 0xFFFF)
    bad_format.write_bytes(_repair_header_crc(data))
    try:
        MultaeReader(bad_format)
    except MultaeFormatError:
        pass
    else:
        raise AssertionError("unknown format should fail")

    # duplicate explicit ids are rejected before writing
    try:
        write_multae(
            tmp / "dup-write.multae",
            [
                NewPacket(data=b"a", packet_id=4),
                NewPacket(data=b"b", packet_id=4),
            ],
        )
    except Exception as exc:
        assert "duplicate" in str(exc).lower()
    else:
        raise AssertionError("duplicate input ids should fail")

    # exactly one data/source is required
    for kwargs in ({}, {"data": b"x", "source": tmp / "x"}):
        try:
            NewPacket(**kwargs)
        except ValueError:
            pass
        else:
            raise AssertionError("bad packet input should fail")

    # CLI smoke tests
    cli = tmp / "book-cli.multae"
    write_multae(
        cli,
        [
            NewPacket(data=b"hello", format="text/markdown", role="body"),
            NewPacket(data=b"image", format="image/png", role="cover"),
        ],
    )
    env = dict(os.environ)
    listing = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "multae_cli.py"), "list", str(cli), "--json"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    rows = json.loads(listing.stdout)
    assert [row["id"] for row in rows] == [1, 2], rows
    extracted = tmp / "cli-extract.bin"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "multae_cli.py"),
            "extract",
            str(cli),
            "2",
            str(extracted),
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert extracted.read_bytes() == b"image"
    subprocess.run(
        [sys.executable, str(ROOT / "tools" / "multae_cli.py"), "verify", str(cli)],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    new_text = tmp / "new.md"
    new_text.write_bytes(b"# new")
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "multae_cli.py"),
            "replace",
            str(cli),
            "1",
            str(new_text),
            "--mime",
            "text/markdown",
            "--role",
            "caption",
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    extra = tmp / "extra.bin"
    extra.write_bytes(b"extra")
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools" / "multae_cli.py"),
            "append",
            str(cli),
            str(extra),
            "--mime",
            "application/x-test",
            "--role",
            "attachment",
        ],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    listing = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "multae_cli.py"), "list", str(cli), "--json"],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    rows = json.loads(listing.stdout)
    assert [row["id"] for row in rows] == [1, 2, 3], rows
    assert rows[0]["format"] == "text/markdown"
    assert rows[0]["role"] == "caption"
    assert rows[2]["role"] == "attachment"

print("multae ok")

# -- v1: sequential packets and PUA anchors -------------------------------
from category_app.multae import (  # noqa: E402
    MediaItem,
    token_for_index,
    write_v1_document,
)

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    v1 = tmp / "v1.multae"
    png = b"\x89PNG\r\n\x1a\nv1-image"
    other = b"v1-file"
    source = tmp / "note.txt"
    source.write_bytes(other)
    v1_text = "# v1\n\n" + token_for_index(0) + "\n\n" + token_for_index(1) + "\n"
    write_v1_document(
        v1,
        v1_text,
        [
            MediaItem(data=png, mime="image/png", title="cover", role="cover", meta="w=240|align=center"),
            MediaItem(source=source, mime="text/plain", title="note", role="attachment"),
        ],
    )
    with MultaeReader(v1) as reader:
        assert reader.version == 2
        assert [p.packet_id for p in reader.packets] == [1, 2, 3]
        assert reader.format_of(1) == "text/markdown"
        assert reader.format_of(2) == "image/png"
        assert reader.read_packet(2) == png
        assert reader.read_packet(3) == other
        assert "{{multae:2}}" in reader.read_packet(1).decode()
        assert reader._v1_media[0].meta == "w=240|align=center"
        assert reader.verify() == 3

    replace_packet(v1, 1, data=("# edited\n\n" + token_for_index(0) + "\n").encode())
    with MultaeReader(v1) as reader:
        assert reader.read_packet(1).decode().startswith("# edited")
        assert reader._v1_media[0].meta == "w=240|align=center"
        assert len(reader.packets) == 2  # the unreferenced note is dropped by replace
        assert reader.read_packet(2) == png

    append_packet(v1, data=b"tail", format="text/plain", role="attachment")
    with MultaeReader(v1) as reader:
        assert len(reader.packets) == 2
        assert reader.read_packet(1).decode().endswith("tail")

    delete_packet(v1, 2)
    with MultaeReader(v1) as reader:
        assert len(reader.packets) == 1
        assert "{{multae:2" not in reader.read_packet(1).decode()

    v1_mid = tmp / "v1-mid.multae"
    write_v1_document(
        v1_mid,
        "A" + token_for_index(0) + "B" + token_for_index(1) + "C" + token_for_index(2) + "D",
        [
            MediaItem(data=b"one", mime="image/png", title="one", role="attachment"),
            MediaItem(data=b"two", mime="image/png", title="two", role="attachment"),
            MediaItem(data=b"three", mime="image/png", title="three", role="attachment"),
        ],
    )
    delete_packet(v1_mid, 3)  # remove the middle media, not the last one
    with MultaeReader(v1_mid) as reader:
        assert [p.packet_id for p in reader.packets] == [1, 2, 3]
        assert [reader.read_packet(pid) for pid in (2, 3)] == [b"one", b"three"]
        mid_text = reader.read_packet(1).decode()
        assert "{{multae:2}}" in mid_text
        assert "{{multae:3}}" in mid_text
        assert "{{multae:4" not in mid_text

    v1_dup = tmp / "v1-dup.multae"
    write_v1_document(
        v1_dup,
        "A" + token_for_index(1) + "B" + token_for_index(0) + "C" + token_for_index(1) + "D",
        [
            MediaItem(data=b"zero", mime="image/png", title="zero", role="attachment"),
            MediaItem(data=b"one", mime="image/png", title="one", role="attachment"),
        ],
    )
    with MultaeReader(v1_dup) as reader:
        assert [p.packet_id for p in reader.packets] == [1, 2, 3]
        assert reader.read_packet(2) == b"one"  # first token wins canonical order
        assert reader.read_packet(3) == b"zero"
        dup_text = reader.read_packet(1).decode()
        assert dup_text == "A{{multae:2}}B{{multae:3}}C{{multae:2}}D"

    source_file = tmp / "source-slice.bin"
    source_file.write_bytes(b"HEADER-payload-tail")
    source_fd = os.open(source_file, os.O_RDONLY)
    try:
        v1_source = tmp / "v1-source.multae"
        write_v1_document(
            v1_source,
            "source " + token_for_index(0) + "\n",
            [
                MediaItem(
                    source_fd=source_fd,
                    source_offset=7,
                    source_length=7,
                    mime="video/mp4",
                    title="slice",
                    role="attachment",
                )
            ],
        )
        with MultaeReader(v1_source) as reader:
            assert reader.read_packet(2) == b"payload"
    finally:
        os.close(source_fd)

    v1_empty = tmp / "v1-empty.multae"
    write_v1_document(v1_empty, "", [], allow_empty=True)
    with MultaeReader(v1_empty) as reader:
        assert reader.version == 2
        assert len(reader.packets) == 0
        assert reader.verify() == 0

    assert standalone.MultaeReader is MultaeReader
    cli = subprocess.run(
        [sys.executable, "-m", "multae", "list", str(v1_empty)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert cli.returncode == 0, cli.stderr
    assert "version=2" in cli.stdout

# -- block-level preview cache -------------------------------------------
cache = BodyCache()
cache_text = "# A\n\nfirst paragraph\n\nsecond paragraph\n"
assert cache.render(cache_text) == render_body(cache_text)
cache_next = cache_text.replace("first paragraph", "first paragraph changed")
assert cache.render(cache_next) == render_body(cache_next)
assert cache.render(cache_next) == cache.render(cache_next)
list_text = "- one\n- two\n\nplain paragraph\n"
assert split_blocks(list_text) is None
assert BodyCache().render(list_text) == render_body(list_text)
quote_text = "> quoted\n\nplain paragraph\n"
assert split_blocks(quote_text) is None
assert BodyCache().render(quote_text) == render_body(quote_text)
ref_text = "see [docs]\n\n[docs]: https://example.com\n"
assert split_blocks(ref_text) is None
assert BodyCache().render(ref_text) == render_body(ref_text)
multi_cache = BodyCache()
multi_text = "one\n\ntwo\n\nthree\n"
assert multi_cache.render(multi_text) == render_body(multi_text)
multi_next = "ONE\n\nTWO\n\nthree\n"
assert multi_cache.render(multi_next) == render_body(multi_next)
code_text = "```python\nprint(1)\n\nprint(2)\n```\n\nplain paragraph\n"
code_cache = BodyCache()
assert code_cache.render(code_text) == render_body(code_text)
assert code_cache.render(code_text.replace("plain paragraph", "plain paragraph changed")) == render_body(code_text.replace("plain paragraph", "plain paragraph changed"))
print("body cache ok")

pending_html = render_body(
    "{{multae:1}}",
    {1: ("video/mp4", None)},
    media_url=lambda _id, _mime: "http://127.0.0.1/proxy/1",
    pending_media={1},
)
assert "multae-video-pending" in pending_html
assert "流畅预览生成中" in pending_html
assert "<video" not in pending_html, pending_html
ready_html = render_body(
    "{{multae:1}}",
    {1: ("video/mp4", None)},
    media_url=lambda _id, _mime: "http://127.0.0.1/proxy/1",
    pending_media=set(),
)
assert "multae-video-pending" not in ready_html
assert "<video" in ready_html and "http://127.0.0.1/proxy/1" in ready_html
print("pending video ok")

category_ref_html = render_body(
    "see {{category:7}} and {{file:8}}",
    file_refs={
        7: ("notes.md", "text/markdown", 1234),
        8: ("legacy.txt", "text/plain", 42),
    },
)
assert 'data-file-id="7"' in category_ref_html, category_ref_html
assert 'data-file-id="8"' in category_ref_html, category_ref_html
assert "notes.md" in category_ref_html and "legacy.txt" in category_ref_html
assert "{{category:7}}" not in category_ref_html
print("category file refs ok")
