"""Reader/writer for sequential ``.multae`` containers.

This module is UI-independent and can be used as a standalone library.  It
supports the legacy v0 table layout below and the v1 sequential layout (wire
version 2) used by the current editor.  It does not interpret media formats;
callers use the packet MIME type to decide how to present the content.

Layout (all integers little-endian, strings UTF-8 without a trailing NUL)::

    header (64 bytes)
    format table
    role table
    packet table
    payloads

The packet table is stored in document order.  Payload offsets are absolute
from the beginning of the file.  ``header_crc32`` covers the header and all
three tables (with the checksum field itself zeroed), while each packet has its
own CRC32 over its payload.
"""

from __future__ import annotations

import os
import re
import stat
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator, Sequence

MAGIC = b"MULTAE\0\0"
VERSION = 1
VERSION_V1 = 2
TOKEN_BASE = 0xF0000
TOKEN_CAPACITY = 0x10000
TOKEN_END = TOKEN_BASE + TOKEN_CAPACITY
HEADER_SIZE = 64
HEADER_CRC_OFFSET = 56

# magic, version, flags, header_size, format_count, role_count, packet_count,
# format_table_offset, role_table_offset, packet_table_offset, payload_offset,
# header_crc32, reserved
HEADER_STRUCT = struct.Struct("<8sHHIHHIQQQQII")

# v1 (wire version 2): 64-byte file header, then a sequence of 64-byte packet
# headers with their variable-length strings, then payloads.
HEADER_V1_STRUCT = struct.Struct("<8sHHIIQQI24x")
HEADER_V1_CRC_OFFSET = 36
PACKET_V1_STRUCT = struct.Struct("<BBHHHBHBQQI32x")
PACKET_V1_KIND_TEXT = 1
PACKET_V1_KIND_MEDIA = 2

_PRESENTATION_TOKEN_RE = re.compile(r"\{\{multae:(\d+)(?:\|([^{}]*))?\}\}")
FORMAT_ENTRY_STRUCT = struct.Struct("<HH")
ROLE_ENTRY_STRUCT = struct.Struct("<BB")
PACKET_STRUCT = struct.Struct("<IQQHBBI")

FORMAT_OCTET_STREAM = "application/octet-stream"
DEFAULT_ROLE = "body"

# Role ids are file-local but these names have stable meanings across files.
STANDARD_ROLES: dict[str, int] = {
    "unknown": 0,
    "body": 1,
    "caption": 2,
    "cover": 3,
    "attachment": 4,
    "diagram": 5,
    "transcript": 6,
}
_FIRST_CUSTOM_ROLE = 7

_COPY_CHUNK = 1024 * 1024


class MultaeError(Exception):
    """Base class for container errors."""


class MultaeFormatError(MultaeError):
    """The file is not a valid ``.multae`` v0 container."""


class MultaeChecksumError(MultaeFormatError):
    """A stored CRC32 does not match its content."""


class MultaeNotFoundError(MultaeError):
    """A requested packet id does not exist."""


@dataclass(frozen=True)
class PacketInfo:
    """Metadata for one packet, without loading its payload."""

    packet_id: int
    offset: int
    length: int
    format_id: int
    role_id: int
    flags: int
    crc32: int


@dataclass
class NewPacket:
    """A packet to write.

    Exactly one of ``data`` and ``source`` must be supplied.  ``source`` is
    read from disk while writing, so large media does not have to be held in
    memory by the caller.
    """

    data: bytes | bytearray | memoryview | None = None
    source: str | os.PathLike[str] | None = None
    format: str = FORMAT_OCTET_STREAM
    role: str = DEFAULT_ROLE
    flags: int = 0
    packet_id: int = 0

    def __post_init__(self) -> None:
        if (self.data is None) == (self.source is None):
            raise ValueError("exactly one of data and source is required")
        if self.data is not None and not isinstance(
            self.data, (bytes, bytearray, memoryview)
        ):
            raise TypeError("data must be bytes-like")
        if not isinstance(self.format, str) or not self.format:
            raise ValueError("format must be a non-empty MIME string")
        if not isinstance(self.role, str) or not self.role:
            raise ValueError("role must be a non-empty name")
        if not 0 <= self.flags <= 0xFF:
            raise ValueError("flags must fit in one byte")
        if not 0 <= self.packet_id <= 0xFFFFFFFF:
            raise ValueError("packet_id must be a u32 (0 means allocate)")


@dataclass(frozen=True)
class V1Media:
    """Metadata for one media packet in a v1 document."""

    index: int
    offset: int
    length: int
    mime: str
    title: str
    role: str
    meta: str
    crc32: int


@dataclass
class MediaItem:
    """A media item to write into a v1 document.

    Supply exactly one of ``data``, ``source`` or ``source_fd``.  ``source``
    and ``source_fd`` may describe a slice (``source_offset`` /
    ``source_length``); the writer copies that slice in chunks, so a large
    video never has to be materialised as one Python bytes object.  ``meta``
    is an opaque UTF-8 string; the built-in viewer stores
    ``w=...|align=...`` there.
    """

    data: bytes | bytearray | memoryview | None = None
    source: str | os.PathLike[str] | None = None
    source_fd: int | None = None
    source_offset: int = 0
    source_length: int | None = None
    mime: str = FORMAT_OCTET_STREAM
    title: str = ""
    role: str = "attachment"
    meta: str = ""

    def __post_init__(self) -> None:
        supplied = sum(
            value is not None
            for value in (self.data, self.source, self.source_fd)
        )
        if supplied != 1:
            raise ValueError(
                "exactly one of data, source and source_fd is required"
            )
        if self.data is not None and not isinstance(
            self.data, (bytes, bytearray, memoryview)
        ):
            raise TypeError("data must be bytes-like")
        if self.source_fd is not None and (
            not isinstance(self.source_fd, int) or self.source_fd < 0
        ):
            raise TypeError("source_fd must be a non-negative file descriptor")
        if self.source_offset < 0:
            raise ValueError("source_offset must not be negative")
        if self.source_length is not None and self.source_length < 0:
            raise ValueError("source_length must not be negative")
        if not isinstance(self.mime, str) or not self.mime:
            raise ValueError("mime must be a non-empty string")
        for name, value, limit in (
            ("mime", self.mime, 0xFFFF),
            ("title", self.title, 0xFFFF),
            ("role", self.role, 0xFF),
            ("meta", self.meta, 0xFFFF),
        ):
            if len(value.encode("utf-8")) > limit:
                raise ValueError(f"{name} is too long")


def token_for_index(index: int) -> str:
    """Return the single supplementary-PUA character for a media index."""
    if not 0 <= index < TOKEN_CAPACITY:
        raise ValueError("media index is out of token range")
    return chr(TOKEN_BASE + index)


def index_for_token(char: str) -> int | None:
    if len(char) != 1:
        return None
    value = ord(char)
    if TOKEN_BASE <= value < TOKEN_END:
        return value - TOKEN_BASE
    return None


def iter_token_text(text: str) -> Iterator[str]:
    """Yield text chunks and token characters (tokens are one character)."""
    start = 0
    for position, char in enumerate(text):
        if index_for_token(char) is None:
            continue
        if start < position:
            yield text[start:position]
        yield char
        start = position + 1
    if start < len(text):
        yield text[start:]


def strip_tokens(text: str) -> str:
    return "".join(
        chunk for chunk in iter_token_text(text) if index_for_token(chunk) is None
    )


def token_indices(text: str) -> list[int]:
    return [
        index
        for index in (index_for_token(char) for char in text)
        if index is not None
    ]


def presentation_to_tokens(text: str, media_ids: Sequence[int]) -> str:
    """Convert in-memory ``{{multae:<id>|meta}}`` tokens to PUA tokens.

    ``media_ids`` gives the packet-id-to-media-order mapping.  This is a
    compatibility helper for the built-in viewer, which still uses the
    readable anchor syntax internally.
    """
    mapping = {packet_id: index for index, packet_id in enumerate(media_ids)}
    out: list[str] = []
    last = 0
    for match in _PRESENTATION_TOKEN_RE.finditer(text):
        out.append(text[last : match.start()])
        try:
            packet_id = int(match.group(1))
        except ValueError:
            packet_id = -1
        try:
            out.append(token_for_index(mapping[packet_id]))
        except KeyError as exc:
            raise MultaeFormatError(
                f"media anchor references unknown packet {packet_id}"
            ) from exc
        last = match.end()
    out.append(text[last:])
    return "".join(out)


def tokens_to_presentation(
    text: str, media_ids: Sequence[int], metas: Sequence[str] | None = None
) -> str:
    """Convert PUA tokens to readable anchors used by the viewer."""
    out: list[str] = []
    for chunk in iter_token_text(text):
        index = index_for_token(chunk)
        if index is None:
            out.append(chunk)
            continue
        if index >= len(media_ids):
            raise MultaeFormatError(f"media anchor {index} has no media packet")
        anchor = "{{multae:" + str(media_ids[index])
        if metas is not None and index < len(metas) and metas[index]:
            anchor += "|" + metas[index]
        anchor += "}}"
        out.append(anchor)
    return "".join(out)


def _read_exact(handle: BinaryIO, count: int) -> bytes:
    data = handle.read(count)
    if len(data) != count:
        raise MultaeFormatError("unexpected end of file")
    return data


def _read_at(handle: BinaryIO, offset: int, count: int) -> bytes:
    handle.seek(offset)
    return _read_exact(handle, count)


def _decode_string(raw: bytes, what: str) -> str:
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MultaeFormatError(f"{what} is not valid UTF-8") from exc
    if not value:
        raise MultaeFormatError(f"{what} must not be empty")
    if "\x00" in value:
        raise MultaeFormatError(f"{what} must not contain NUL")
    return value


def _header_crc(header: bytes, tables: bytes) -> int:
    raw = bytearray(header)
    if len(raw) < HEADER_CRC_OFFSET + 4:
        raise MultaeFormatError("header is too short")
    raw[HEADER_CRC_OFFSET : HEADER_CRC_OFFSET + 4] = b"\x00\0\0\0"
    return zlib.crc32(bytes(raw) + tables) & 0xFFFFFFFF


class MultaeReader:
    """Read a ``.multae`` file, loading metadata eagerly and payloads lazily."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._handle = self.path.open("rb")
        self._file_size = os.fstat(self._handle.fileno()).st_size
        self.header_flags = 0
        self.header_size = HEADER_SIZE
        self.formats: dict[int, str] = {}
        self.roles: dict[int, str] = {}
        self.packets: tuple[PacketInfo, ...] = ()
        self._by_id: dict[int, PacketInfo] = {}
        self.payload_offset = 0
        self.version = 0
        self._virtual: dict[int, bytes] = {}
        self._v1_text: str = ""
        self._v1_media: tuple[V1Media, ...] = ()
        self._v1_text_format = "text/markdown"
        self._v1_text_packet_id = 1
        try:
            self._parse()
        except BaseException:
            self._handle.close()
            raise

    def _parse(self) -> None:
        if self._file_size < HEADER_SIZE:
            raise MultaeFormatError("file is shorter than the header")
        raw_header = _read_at(self._handle, 0, HEADER_SIZE)
        magic = raw_header[:8]
        version = struct.unpack_from("<H", raw_header, 8)[0]
        if magic == MAGIC and version == VERSION_V1:
            self._parse_v1(raw_header)
            return
        if magic != MAGIC:
            raise MultaeFormatError("bad magic")
        self._parse_v0(raw_header)

    def _parse_v0(self, raw_header: bytes) -> None:
        (
            magic,
            version,
            flags,
            header_size,
            format_count,
            role_count,
            packet_count,
            format_offset,
            role_offset,
            packet_offset,
            payload_offset,
            header_crc32,
            _reserved,
        ) = HEADER_STRUCT.unpack(raw_header)

        if version != VERSION:
            raise MultaeFormatError(f"unsupported version {version}")
        self.version = VERSION
        if header_size != HEADER_SIZE:
            raise MultaeFormatError(f"unsupported header size {header_size}")
        if not all(
            0 <= value <= 0xFFFFFFFF for value in (format_count, role_count)
        ):
            raise MultaeFormatError("invalid table counts")
        if format_offset != HEADER_SIZE:
            raise MultaeFormatError("format table is not immediately after header")
        if role_offset < format_offset:
            raise MultaeFormatError("invalid role table offset")
        if packet_offset < role_offset:
            raise MultaeFormatError("invalid packet table offset")
        if payload_offset < packet_offset:
            raise MultaeFormatError("invalid payload offset")
        if payload_offset > self._file_size:
            raise MultaeFormatError("payload offset is past end of file")

        format_size = role_offset - format_offset
        role_size = packet_offset - role_offset
        packet_size = PACKET_STRUCT.size * packet_count
        if packet_offset + packet_size != payload_offset:
            raise MultaeFormatError("packet table does not end at payload offset")
        if format_offset + format_size + role_size + packet_size != payload_offset:
            raise MultaeFormatError("metadata tables are not contiguous")
        if payload_offset > self._file_size:
            raise MultaeFormatError("payload is past end of file")

        format_bytes = _read_at(self._handle, format_offset, format_size)
        role_bytes = _read_at(self._handle, role_offset, role_size)
        packet_bytes = _read_at(self._handle, packet_offset, packet_size)
        tables = format_bytes + role_bytes + packet_bytes

        actual_crc = _header_crc(raw_header, tables)
        if actual_crc != header_crc32:
            raise MultaeChecksumError("header checksum mismatch")

        self.header_flags = flags
        self.header_size = header_size
        self.formats = self._parse_formats(format_bytes)
        self.roles = self._parse_roles(role_bytes)
        self.packets = self._parse_packets(packet_bytes, payload_offset)
        if len(self.formats) != format_count:
            raise MultaeFormatError("format table count mismatch")
        if len(self.roles) != role_count:
            raise MultaeFormatError("role table count mismatch")
        if len(self.packets) != packet_count:
            raise MultaeFormatError("packet table count mismatch")
        self.payload_offset = payload_offset
        self._by_id = {packet.packet_id: packet for packet in self.packets}
        self._validate_packets()

    def _parse_v1(self, raw_header: bytes) -> None:
        (
            magic,
            version,
            flags,
            header_size,
            packet_count,
            first_packet,
            payload_offset,
            header_crc32,
        ) = HEADER_V1_STRUCT.unpack(raw_header)
        if magic != MAGIC or version != VERSION_V1:
            raise MultaeFormatError("bad v1 signature")
        if header_size != HEADER_SIZE:
            raise MultaeFormatError(f"unsupported header size {header_size}")
        if first_packet != HEADER_SIZE:
            raise MultaeFormatError("v1 metadata does not start after header")
        if payload_offset < first_packet or payload_offset > self._file_size:
            raise MultaeFormatError("v1 payload offset is invalid")
        metadata = _read_at(self._handle, first_packet, payload_offset - first_packet)
        crc_header = bytearray(raw_header)
        crc_header[HEADER_V1_CRC_OFFSET : HEADER_V1_CRC_OFFSET + 4] = b"\0\0\0\0"
        actual_crc = zlib.crc32(bytes(crc_header) + metadata) & 0xFFFFFFFF
        if actual_crc != header_crc32:
            raise MultaeChecksumError("v1 header checksum mismatch")

        records: list[dict[str, object]] = []
        pos = 0
        for ordinal in range(packet_count):
            if pos + PACKET_V1_STRUCT.size > len(metadata):
                raise MultaeFormatError("truncated v1 packet header")
            (
                kind,
                packet_flags,
                packet_header_size,
                mime_len,
                title_len,
                role_len,
                meta_len,
                _reserved,
                data_offset,
                data_length,
                data_crc32,
            ) = PACKET_V1_STRUCT.unpack_from(metadata, pos)
            if packet_header_size != PACKET_V1_STRUCT.size:
                raise MultaeFormatError("unsupported v1 packet header size")
            pos += PACKET_V1_STRUCT.size
            strings_len = mime_len + title_len + role_len + meta_len
            if pos + strings_len > len(metadata):
                raise MultaeFormatError("truncated v1 packet strings")
            mime_raw = metadata[pos : pos + mime_len]
            pos += mime_len
            title_raw = metadata[pos : pos + title_len]
            pos += title_len
            role_raw = metadata[pos : pos + role_len]
            pos += role_len
            meta_raw = metadata[pos : pos + meta_len]
            pos += meta_len
            try:
                mime = mime_raw.decode("utf-8")
                title = title_raw.decode("utf-8")
                role = role_raw.decode("utf-8")
                meta = meta_raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise MultaeFormatError("v1 packet string is not UTF-8") from exc
            if not mime:
                raise MultaeFormatError("v1 packet has an empty MIME type")
            if kind not in (PACKET_V1_KIND_TEXT, PACKET_V1_KIND_MEDIA):
                raise MultaeFormatError(f"unknown v1 packet kind {kind}")
            if data_offset < payload_offset:
                raise MultaeFormatError("v1 packet points inside metadata")
            if data_length > self._file_size - data_offset:
                raise MultaeFormatError("v1 packet payload is out of bounds")
            if records and data_offset < int(records[-1]["offset"]):
                raise MultaeFormatError("v1 packets are not in file order")
            if records:
                previous_end = int(records[-1]["offset"]) + int(records[-1]["length"])
                if data_offset < previous_end:
                    raise MultaeFormatError("v1 packet payloads overlap")
            records.append(
                {
                    "kind": kind,
                    "flags": packet_flags,
                    "mime": mime,
                    "title": title,
                    "role": role,
                    "meta": meta,
                    "offset": data_offset,
                    "length": data_length,
                    "crc32": data_crc32,
                }
            )
        if pos != len(metadata):
            raise MultaeFormatError("unexpected bytes at end of v1 metadata")

        formats: dict[int, str] = {}
        roles: dict[int, str] = {}

        def format_id(mime: str) -> int:
            for key, value in formats.items():
                if value == mime:
                    return key
            key = len(formats) + 1
            formats[key] = mime
            return key

        def role_id(role: str) -> int:
            for key, value in roles.items():
                if value == role:
                    return key
            key = len(roles) + 1
            roles[key] = role
            return key

        text_parts: list[str] = []
        text_mime = "text/markdown"
        media: list[dict[str, object]] = []
        for record in records:
            if record["kind"] == PACKET_V1_KIND_TEXT:
                raw = _read_at(self._handle, int(record["offset"]), int(record["length"]))
                actual = zlib.crc32(raw) & 0xFFFFFFFF
                if actual != record["crc32"]:
                    raise MultaeChecksumError("v1 text checksum mismatch")
                try:
                    text_parts.append(raw.decode("utf-8"))
                except UnicodeDecodeError as exc:
                    raise MultaeFormatError("v1 text is not valid UTF-8") from exc
                text_mime = str(record["mime"])
            else:
                media.append(record)

        raw_text = "".join(text_parts)
        media_ids = [index + 2 for index in range(len(media))]
        # A media packet's layout metadata lives on the MEDIA record, not in
        # the editable token.  The viewer exposes plain ``{{multae:N}}``.
        presentation = tokens_to_presentation(raw_text, media_ids)
        text_info = PacketInfo(
            packet_id=1,
            offset=0,
            length=len(presentation.encode("utf-8")),
            format_id=format_id(text_mime),
            role_id=role_id("body"),
            flags=0,
            crc32=zlib.crc32(presentation.encode("utf-8")) & 0xFFFFFFFF,
        )
        media_infos: list[PacketInfo] = []
        for index, record in enumerate(media):
            media_infos.append(
                PacketInfo(
                    packet_id=index + 2,
                    offset=int(record["offset"]),
                    length=int(record["length"]),
                    format_id=format_id(str(record["mime"])),
                    role_id=role_id(str(record["role"])),
                    flags=int(record["flags"]),
                    crc32=int(record["crc32"]),
                )
            )
        packets = [text_info, *media_infos] if media or raw_text else []
        self.version = VERSION_V1
        self.header_flags = flags
        self.header_size = header_size
        self.payload_offset = payload_offset
        self.formats = formats
        self.roles = roles
        self.packets = tuple(packets)
        self._by_id = {packet.packet_id: packet for packet in self.packets}
        self._virtual = {1: presentation.encode("utf-8")} if packets else {}
        self._v1_text = presentation
        self._v1_text_format = text_mime
        self._v1_text_packet_id = 1
        self._v1_media = tuple(
            V1Media(
                index=index,
                offset=int(record["offset"]),
                length=int(record["length"]),
                mime=str(record["mime"]),
                title=str(record["title"]),
                role=str(record["role"]),
                meta=str(record["meta"]),
                crc32=int(record["crc32"]),
            )
            for index, record in enumerate(media)
        )

    @staticmethod
    def _parse_formats(raw: bytes) -> dict[int, str]:
        formats: dict[int, str] = {}
        pos = 0
        while pos < len(raw):
            if pos + FORMAT_ENTRY_STRUCT.size > len(raw):
                raise MultaeFormatError("truncated format table")
            format_id, mime_len = FORMAT_ENTRY_STRUCT.unpack_from(raw, pos)
            pos += FORMAT_ENTRY_STRUCT.size
            end = pos + mime_len
            if end > len(raw):
                raise MultaeFormatError("truncated MIME string")
            mime = _decode_string(raw[pos:end], "MIME type")
            pos = end
            if format_id in formats:
                raise MultaeFormatError(f"duplicate format id {format_id}")
            formats[format_id] = mime
        return formats

    @staticmethod
    def _parse_roles(raw: bytes) -> dict[int, str]:
        roles: dict[int, str] = {}
        pos = 0
        while pos < len(raw):
            if pos + ROLE_ENTRY_STRUCT.size > len(raw):
                raise MultaeFormatError("truncated role table")
            role_id, name_len = ROLE_ENTRY_STRUCT.unpack_from(raw, pos)
            pos += ROLE_ENTRY_STRUCT.size
            end = pos + name_len
            if end > len(raw):
                raise MultaeFormatError("truncated role name")
            name = _decode_string(raw[pos:end], "role name")
            pos = end
            if role_id in roles:
                raise MultaeFormatError(f"duplicate role id {role_id}")
            roles[role_id] = name
        return roles

    def _parse_packets(
        self, raw: bytes, payload_offset: int
    ) -> tuple[PacketInfo, ...]:
        packets: list[PacketInfo] = []
        pos = 0
        while pos < len(raw):
            if pos + PACKET_STRUCT.size > len(raw):
                raise MultaeFormatError("truncated packet table")
            (
                packet_id,
                offset,
                length,
                format_id,
                role_id,
                flags,
                crc32,
            ) = PACKET_STRUCT.unpack_from(raw, pos)
            pos += PACKET_STRUCT.size
            if packet_id == 0:
                raise MultaeFormatError("packet id 0 is reserved")
            if offset < payload_offset:
                raise MultaeFormatError(
                    f"packet {packet_id} points inside metadata"
                )
            if length > self._file_size - offset:
                raise MultaeFormatError(f"packet {packet_id} is out of bounds")
            packets.append(
                PacketInfo(
                    packet_id=packet_id,
                    offset=offset,
                    length=length,
                    format_id=format_id,
                    role_id=role_id,
                    flags=flags,
                    crc32=crc32,
                )
            )
        return tuple(packets)

    def _validate_packets(self) -> None:
        seen: set[int] = set()
        ranges: list[tuple[int, int, int]] = []
        for packet in self.packets:
            if packet.packet_id in seen:
                raise MultaeFormatError(
                    f"duplicate packet id {packet.packet_id}"
                )
            seen.add(packet.packet_id)
            if packet.format_id not in self.formats:
                raise MultaeFormatError(
                    f"packet {packet.packet_id} references unknown format "
                    f"{packet.format_id}"
                )
            if packet.role_id not in self.roles:
                raise MultaeFormatError(
                    f"packet {packet.packet_id} references unknown role "
                    f"{packet.role_id}"
                )
            if packet.length:
                ranges.append(
                    (
                        packet.offset,
                        packet.offset + packet.length,
                        packet.packet_id,
                    )
                )

        ranges.sort()
        for (start, end, packet_id), (next_start, _next_end, next_id) in zip(
            ranges, ranges[1:]
        ):
            if start < end and next_start < end:
                raise MultaeFormatError(
                    f"packets {packet_id} and {next_id} overlap"
                )

    @property
    def packet_count(self) -> int:
        return len(self.packets)

    def __len__(self) -> int:
        return len(self.packets)

    def __iter__(self) -> Iterator[PacketInfo]:
        return iter(self.packets)

    def format_of(self, packet: PacketInfo | int) -> str:
        info = self._packet_info(packet)
        return self.formats[info.format_id]

    def role_of(self, packet: PacketInfo | int) -> str:
        info = self._packet_info(packet)
        return self.roles[info.role_id]

    def _packet_info(self, packet: PacketInfo | int) -> PacketInfo:
        if isinstance(packet, PacketInfo):
            return packet
        try:
            return self._by_id[packet]
        except KeyError as exc:
            raise MultaeNotFoundError(f"packet {packet} not found") from exc

    def read_packet(self, packet_id: int) -> bytes:
        info = self._packet_info(packet_id)
        virtual = self._virtual.get(packet_id)
        if virtual is not None:
            raw = virtual
        else:
            raw = _read_at(self._handle, info.offset, info.length)
        actual = zlib.crc32(raw) & 0xFFFFFFFF
        if actual != info.crc32:
            raise MultaeChecksumError(
                f"packet {packet_id} checksum mismatch"
            )
        return raw

    def iter_packet(
        self, packet_id: int, *, chunk_size: int = _COPY_CHUNK
    ) -> Iterator[bytes]:
        """Yield a packet in chunks and verify its CRC after the last chunk."""
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")
        info = self._packet_info(packet_id)
        virtual = self._virtual.get(packet_id)
        if virtual is not None:
            for start in range(0, len(virtual), chunk_size):
                yield virtual[start : start + chunk_size]
            if (zlib.crc32(virtual) & 0xFFFFFFFF) != info.crc32:
                raise MultaeChecksumError(
                    f"packet {packet_id} checksum mismatch"
                )
            return
        with self.path.open("rb") as handle:
            handle.seek(info.offset)
            remaining = info.length
            crc = 0
            while remaining:
                chunk = handle.read(min(chunk_size, remaining))
                if not chunk:
                    raise MultaeFormatError(
                        f"packet {packet_id} ended early"
                    )
                crc = zlib.crc32(chunk, crc)
                remaining -= len(chunk)
                yield chunk
            if (crc & 0xFFFFFFFF) != info.crc32:
                raise MultaeChecksumError(
                    f"packet {packet_id} checksum mismatch"
                )

    def copy_packet(self, packet_id: int, target: BinaryIO) -> int:
        """Stream one packet into an open binary writer, verifying its CRC."""
        info = self._packet_info(packet_id)
        for chunk in self.iter_packet(packet_id):
            target.write(chunk)
        return info.length

    def extract(self, packet_id: int, destination: str | os.PathLike[str]) -> Path:
        path = Path(destination)
        mode = 0o644
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
        except FileNotFoundError:
            pass
        fd, temp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
        )
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                self.copy_packet(packet_id, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp, mode)
            os.replace(temp, path)
            return path
        except BaseException:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
            raise

    def verify(self) -> int:
        for packet in self.packets:
            self.read_packet(packet.packet_id)
        return len(self.packets)

    def close(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle is not None and not handle.closed:
            handle.close()

    def __enter__(self) -> "MultaeReader":
        return self

    def __exit__(self, _exc_type, _exc, _tb) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def summary(self) -> list[dict[str, object]]:
        return [
            {
                "id": packet.packet_id,
                "format": self.formats[packet.format_id],
                "role": self.roles[packet.role_id],
                "length": packet.length,
                "flags": packet.flags,
                "crc32": packet.crc32,
            }
            for packet in self.packets
        ]


def _packet_length(packet: NewPacket) -> int:
    if packet.source is not None:
        source = Path(packet.source)
        try:
            st = source.stat()
        except OSError as exc:
            raise MultaeError(f"cannot stat source {source}: {exc}") from exc
        if not stat.S_ISREG(st.st_mode):
            raise MultaeError(f"source is not a regular file: {source}")
        return st.st_size
    assert packet.data is not None
    return len(packet.data)


def _allocate_packet_ids(packets: Sequence[NewPacket]) -> list[int]:
    used: set[int] = set()
    for packet in packets:
        if packet.packet_id:
            if packet.packet_id in used:
                raise MultaeError(f"duplicate packet id {packet.packet_id}")
            used.add(packet.packet_id)
    ids: list[int] = []
    next_id = 1
    for packet in packets:
        if packet.packet_id:
            ids.append(packet.packet_id)
            continue
        while next_id in used:
            next_id += 1
        if next_id > 0xFFFFFFFF:
            raise MultaeError("too many packets")
        ids.append(next_id)
        used.add(next_id)
        next_id += 1
    return ids


def _build_format_table(packets: Sequence[NewPacket]) -> tuple[bytes, dict[str, int]]:
    names: list[str] = []
    for packet in packets:
        if packet.format not in names:
            names.append(packet.format)
    format_ids: dict[str, int] = {}
    next_id = 1
    for name in names:
        raw = name.encode("utf-8")
        if len(raw) > 0xFFFF:
            raise MultaeError("MIME type is too long")
        if name == FORMAT_OCTET_STREAM:
            format_ids[name] = 0
        else:
            if next_id > 0xFFFF:
                raise MultaeError("too many formats")
            format_ids[name] = next_id
            next_id += 1
    if len(format_ids) > 0xFFFF:
        raise MultaeError("too many formats")
    table = bytearray()
    for name, format_id in sorted(format_ids.items(), key=lambda item: item[1]):
        raw = name.encode("utf-8")
        table += FORMAT_ENTRY_STRUCT.pack(format_id, len(raw))
        table += raw
    return bytes(table), format_ids


def _build_role_table(packets: Sequence[NewPacket]) -> tuple[bytes, dict[str, int]]:
    role_ids: dict[str, int] = {}
    next_id = _FIRST_CUSTOM_ROLE
    for packet in packets:
        name = packet.role
        if name in role_ids:
            continue
        if name in STANDARD_ROLES:
            role_ids[name] = STANDARD_ROLES[name]
            continue
        if next_id > 0xFF:
            raise MultaeError("too many roles")
        role_ids[name] = next_id
        next_id += 1
    table = bytearray()
    for name, role_id in sorted(role_ids.items(), key=lambda item: item[1]):
        raw = name.encode("utf-8")
        if not 1 <= len(raw) <= 0xFF:
            raise MultaeError("role name is too long")
        table += ROLE_ENTRY_STRUCT.pack(role_id, len(raw))
        table += raw
    return bytes(table), role_ids


def _copy_source(
    handle: BinaryIO, source: Path, expected: int
) -> tuple[int, int]:
    crc = 0
    remaining = expected
    with source.open("rb") as src:
        while remaining:
            chunk = src.read(min(_COPY_CHUNK, remaining))
            if not chunk:
                raise MultaeError(f"source ended early: {source}")
            handle.write(chunk)
            crc = zlib.crc32(chunk, crc)
            remaining -= len(chunk)
        if src.read(1):
            raise MultaeError(f"source changed while writing: {source}")
    return crc & 0xFFFFFFFF, expected


def _atomic_target(
    destination: Path, *, atomic: bool
) -> tuple[BinaryIO, Path | None, int]:
    if not atomic:
        return destination.open("w+b"), None, 0
    mode = 0o644
    try:
        mode = stat.S_IMODE(destination.stat().st_mode)
    except FileNotFoundError:
        pass
    fd, temp_name = tempfile.mkstemp(
        dir=str(destination.parent), prefix=f".{destination.name}.", suffix=".tmp"
    )
    return os.fdopen(fd, "w+b"), Path(temp_name), mode


def write_multae(
    path: str | os.PathLike[str],
    packets: Iterable[NewPacket],
    *,
    atomic: bool = True,
) -> Path:
    """Write packets to ``path`` in document order.

    ``atomic=True`` writes a sibling temporary file and replaces the target
    only after the full container has been flushed.  Source paths are read in
    chunks, so callers can pass large media without loading it into memory.
    """
    destination = Path(path)
    packet_list = list(packets)
    if len(packet_list) > 0xFFFFFFFF:
        raise MultaeError("too many packets")

    lengths = [_packet_length(packet) for packet in packet_list]
    packet_ids = _allocate_packet_ids(packet_list)
    format_table, format_ids = _build_format_table(packet_list)
    role_table, role_ids = _build_role_table(packet_list)

    format_offset = HEADER_SIZE
    role_offset = format_offset + len(format_table)
    packet_offset = role_offset + len(role_table)
    payload_offset = packet_offset + PACKET_STRUCT.size * len(packet_list)

    entries: list[tuple[int, int, int, int, int, int, int]] = []
    cursor = payload_offset
    for packet, packet_id, length in zip(packet_list, packet_ids, lengths):
        format_id = format_ids[packet.format]
        role_id = role_ids[packet.role]
        entries.append(
            (packet_id, cursor, length, format_id, role_id, packet.flags, 0)
        )
        cursor += length

    header_zero = HEADER_STRUCT.pack(
        MAGIC,
        VERSION,
        0,
        HEADER_SIZE,
        len(format_ids),
        len(role_ids),
        len(packet_list),
        format_offset,
        role_offset,
        packet_offset,
        payload_offset,
        0,
        0,
    )
    placeholder_table = b"\x00" * (PACKET_STRUCT.size * len(packet_list))

    handle, temp_path, mode = _atomic_target(destination, atomic=atomic)
    try:
        handle.write(header_zero)
        handle.write(format_table)
        handle.write(role_table)
        handle.write(placeholder_table)

        actual_entries: list[tuple[int, int, int, int, int, int, int]] = []
        for index, (packet, packet_id, length) in enumerate(
            zip(packet_list, packet_ids, lengths)
        ):
            offset = handle.tell()
            if offset != entries[index][1]:
                raise MultaeError("internal payload offset mismatch")
            if packet.source is not None:
                crc, written = _copy_source(handle, Path(packet.source), length)
            else:
                assert packet.data is not None
                raw = bytes(packet.data)
                if len(raw) != length:
                    raise MultaeError("packet data changed while writing")
                handle.write(raw)
                crc = zlib.crc32(raw) & 0xFFFFFFFF
                written = len(raw)
            if written != length:
                raise MultaeError("packet length changed while writing")
            actual_entries.append(
                (packet_id, offset, length, format_ids[packet.format],
                 role_ids[packet.role], packet.flags, crc)
            )

        packet_table = b"".join(
            PACKET_STRUCT.pack(*entry) for entry in actual_entries
        )
        handle.seek(packet_offset)
        handle.write(packet_table)

        header_crc = _header_crc(
            header_zero, format_table + role_table + packet_table
        )
        final_header = HEADER_STRUCT.pack(
            MAGIC,
            VERSION,
            0,
            HEADER_SIZE,
            len(format_ids),
            len(role_ids),
            len(packet_list),
            format_offset,
            role_offset,
            packet_offset,
            payload_offset,
            header_crc,
            0,
        )
        handle.seek(0)
        handle.write(final_header)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None

        if temp_path is not None:
            os.chmod(temp_path, mode)
            os.replace(temp_path, destination)
            temp_path = None
            try:
                dir_fd = os.open(
                    str(destination.parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                )
            except OSError:
                pass
            else:
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        return destination
    except BaseException:
        if handle is not None:
            handle.close()
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
        raise


def replace_packet(
    path: str | os.PathLike[str],
    packet_id: int,
    *,
    data: bytes | bytearray | memoryview | None = None,
    source: str | os.PathLike[str] | None = None,
    format: str | None = None,
    role: str | None = None,
    flags: int | None = None,
    atomic: bool = True,
) -> Path:
    """Replace one packet while preserving all other packets and metadata."""
    with MultaeReader(path) as reader:
        if reader.version == VERSION_V1:
            return _v1_replace_packet(
                path,
                reader,
                packet_id,
                data=data,
                source=source,
                format=format,
                role=role,
                flags=flags,
                atomic=atomic,
            )
        if packet_id not in {packet.packet_id for packet in reader.packets}:
            raise MultaeNotFoundError(f"packet {packet_id} not found")
        replacement_format = format
        replacement_role = role
        replacement_flags = flags
        for packet in reader.packets:
            if packet.packet_id == packet_id:
                if replacement_format is None:
                    replacement_format = reader.formats[packet.format_id]
                if replacement_role is None:
                    replacement_role = reader.roles[packet.role_id]
                if replacement_flags is None:
                    replacement_flags = packet.flags
                break

        packets: list[NewPacket] = []
        for packet in reader.packets:
            if packet.packet_id == packet_id:
                packets.append(
                    NewPacket(
                        data=data,
                        source=source,
                        format=replacement_format,
                        role=replacement_role,
                        flags=replacement_flags,
                        packet_id=packet.packet_id,
                    )
                )
            else:
                packets.append(
                    NewPacket(
                        data=reader.read_packet(packet.packet_id),
                        format=reader.formats[packet.format_id],
                        role=reader.roles[packet.role_id],
                        flags=packet.flags,
                        packet_id=packet.packet_id,
                    )
                )
    return write_multae(path, packets, atomic=atomic)


def delete_packet(
    path: str | os.PathLike[str],
    packet_id: int,
    *,
    atomic: bool = True,
) -> Path:
    """Delete one packet while preserving the order and ids of all others."""
    with MultaeReader(path) as reader:
        if reader.version == VERSION_V1:
            return _v1_delete_packet(path, reader, packet_id, atomic=atomic)
        if packet_id not in {packet.packet_id for packet in reader.packets}:
            raise MultaeNotFoundError(f"packet {packet_id} not found")
        packets = [
            NewPacket(
                data=reader.read_packet(packet.packet_id),
                format=reader.formats[packet.format_id],
                role=reader.roles[packet.role_id],
                flags=packet.flags,
                packet_id=packet.packet_id,
            )
            for packet in reader.packets
            if packet.packet_id != packet_id
        ]
    return write_multae(path, packets, atomic=atomic)


def append_packet(
    path: str | os.PathLike[str],
    *,
    data: bytes | bytearray | memoryview | None = None,
    source: str | os.PathLike[str] | None = None,
    format: str = FORMAT_OCTET_STREAM,
    role: str = DEFAULT_ROLE,
    flags: int = 0,
    atomic: bool = True,
) -> Path:
    """Append one packet, preserving the existing packet order and ids."""
    with MultaeReader(path) as reader:
        if reader.version == VERSION_V1:
            return _v1_append_packet(
                path,
                reader,
                data=data,
                source=source,
                format=format,
                role=role,
                flags=flags,
                atomic=atomic,
            )
        packets = [
            NewPacket(
                data=reader.read_packet(packet.packet_id),
                format=reader.formats[packet.format_id],
                role=reader.roles[packet.role_id],
                flags=packet.flags,
                packet_id=packet.packet_id,
            )
            for packet in reader.packets
        ]
    packets.append(
        NewPacket(
            data=data,
            source=source,
            format=format,
            role=role,
            flags=flags,
        )
    )
    return write_multae(path, packets, atomic=atomic)


def _v1_media_items(reader: MultaeReader) -> list[MediaItem]:
    """Materialise the media packets of a v1 reader for a full rewrite."""
    if reader.version != VERSION_V1:
        raise MultaeError("not a v1 container")
    items: list[MediaItem] = []
    for media in reader._v1_media:
        packet_id = media.index + 2
        items.append(
            MediaItem(
                data=reader.read_packet(packet_id),
                mime=media.mime,
                title=media.title,
                role=media.role,
                meta=media.meta,
            )
        )
    return items


def _v1_media_ids(reader: MultaeReader) -> list[int]:
    return [media.index + 2 for media in reader._v1_media]


def _v1_text_and_meta(reader: MultaeReader) -> tuple[str, dict[int, str]]:
    """Return the viewer presentation text and per-media metadata."""
    text = reader.read_packet(1).decode("utf-8") if reader.packets else ""
    metas: dict[int, str] = {}
    for match in _PRESENTATION_TOKEN_RE.finditer(text):
        packet_id = int(match.group(1))
        if packet_id in _v1_media_ids(reader) and match.group(2):
            metas[packet_id] = match.group(2)
    return text, metas


def _v1_read_data(
    data: bytes | bytearray | memoryview | None,
    source: str | os.PathLike[str] | None,
) -> bytes:
    if source is not None:
        try:
            return Path(source).read_bytes()
        except OSError as exc:
            raise MultaeError(f"cannot read source {source}: {exc}") from exc
    if data is None:
        raise ValueError("data or source is required")
    return bytes(data)


class _V1Payload:
    """A v1 payload that can be a bytes object or a file/descriptor slice."""

    def __init__(
        self,
        *,
        data: bytes | None = None,
        fd: int | None = None,
        path: Path | None = None,
        offset: int = 0,
        length: int | None = None,
    ) -> None:
        if sum(value is not None for value in (data, fd, path)) != 1:
            raise ValueError("payload needs exactly one data/fd/path source")
        self.data = data
        self.fd = fd
        self.path = path
        self.offset = offset
        if data is not None:
            self.length = len(data)
        else:
            if fd is not None:
                total = os.fstat(fd).st_size
            else:
                assert path is not None
                total = os.stat(path).st_size
            if length is None:
                length = total - offset
            if offset < 0 or length < 0 or offset + length > total:
                raise MultaeError("media source slice is out of bounds")
            self.length = length
        self._crc32: int | None = None

    def chunks(self) -> Iterator[bytes]:
        if self.data is not None:
            if self.data:
                yield self.data
            return
        remaining = self.length
        position = self.offset
        if self.fd is not None:
            while remaining > 0:
                chunk = os.pread(self.fd, min(_COPY_CHUNK, remaining), position)
                if not chunk:
                    raise MultaeError("media source ended unexpectedly")
                yield chunk
                position += len(chunk)
                remaining -= len(chunk)
            return
        assert self.path is not None
        try:
            with self.path.open("rb") as handle:
                handle.seek(self.offset)
                while remaining > 0:
                    chunk = handle.read(min(_COPY_CHUNK, remaining))
                    if not chunk:
                        raise MultaeError("media source ended unexpectedly")
                    yield chunk
                    remaining -= len(chunk)
        except OSError as exc:
            raise MultaeError(f"cannot read media source {self.path}: {exc}") from exc

    @property
    def crc32(self) -> int:
        if self._crc32 is None:
            value = 0
            for chunk in self.chunks():
                value = zlib.crc32(chunk, value)
            self._crc32 = value & 0xFFFFFFFF
        return self._crc32

    def write_to(self, handle: BinaryIO) -> None:
        for chunk in self.chunks():
            handle.write(chunk)


def _v1_payload_for_item(item: MediaItem) -> _V1Payload:
    if item.data is not None:
        return _V1Payload(data=bytes(item.data))
    if item.source_fd is not None:
        return _V1Payload(
            fd=item.source_fd,
            offset=item.source_offset,
            length=item.source_length,
        )
    if item.source is None:
        raise ValueError("media item has no source")
    return _V1Payload(
        path=Path(item.source),
        offset=item.source_offset,
        length=item.source_length,
    )


def _v1_specs(
    text: str,
    media: Sequence[MediaItem],
    *,
    text_format: str = "text/markdown",
    include_orphans: bool = False,
    allow_empty: bool = False,
) -> list[dict[str, object]]:
    specs: list[dict[str, object]] = []
    pending: list[str] = []
    used: set[int] = set()
    for chunk in iter_token_text(text):
        index = index_for_token(chunk)
        if index is None:
            pending.append(chunk)
            continue
        if index >= len(media):
            raise MultaeFormatError(f"media anchor {index} has no media item")
        # The same media may be referenced more than once.  Emit its MEDIA
        # packet only on the first occurrence; later occurrences stay as the
        # same PUA scalar in a TEXT packet.
        duplicate = index in used
        used.add(index)
        pending.append(chunk)
        if duplicate:
            continue
        if pending:
            raw = "".join(pending).encode("utf-8")
            specs.append(
                {
                    "kind": PACKET_V1_KIND_TEXT,
                    "mime": text_format,
                    "title": "",
                    "role": "body",
                    "meta": "",
                    "payload": _V1Payload(data=raw),
                }
            )
            pending = []
        item = media[index]
        specs.append(
            {
                "kind": PACKET_V1_KIND_MEDIA,
                "mime": item.mime,
                "title": item.title,
                "role": item.role,
                "meta": item.meta,
                "payload": _v1_payload_for_item(item),
            }
        )
    if not specs and allow_empty and not pending:
        return []
    if pending or not specs:
        raw = "".join(pending).encode("utf-8")
        specs.append(
            {
                "kind": PACKET_V1_KIND_TEXT,
                "mime": text_format,
                "title": "",
                "role": "body",
                "meta": "",
                "payload": _V1Payload(data=raw),
            }
        )
    if include_orphans:
        for index, item in enumerate(media):
            if index in used:
                continue
            specs.append(
                {
                    "kind": PACKET_V1_KIND_MEDIA,
                    "mime": item.mime,
                    "title": item.title,
                    "role": item.role,
                    "meta": item.meta,
                    "payload": _v1_payload_for_item(item),
                }
            )
    return specs


def _v1_canonical_document(
    text: str,
    media: Sequence[MediaItem],
    *,
    include_orphans: bool,
) -> tuple[str, list[MediaItem]]:
    """Renumber PUA tokens to match the MEDIA packets that will be written.

    A document may reference the same media several times.  The canonical
    order is the first appearance of each media in the text, followed by
    unreferenced pool items when ``include_orphans`` is set.  Since the wire
    format stores no per-media ids, the PUA scalar must index this canonical
    order rather than the caller's original media list.
    """
    order: list[int] = []
    seen: set[int] = set()
    for chunk in iter_token_text(text):
        index = index_for_token(chunk)
        if index is None:
            continue
        if index >= len(media):
            raise MultaeFormatError(f"media anchor {index} has no media item")
        if index not in seen:
            seen.add(index)
            order.append(index)
    if include_orphans:
        order.extend(index for index in range(len(media)) if index not in seen)
    remap = {old: new for new, old in enumerate(order)}
    if len(remap) == len(media) and all(remap[i] == i for i in range(len(media))):
        rewritten = text
    else:
        out: list[str] = []
        for chunk in iter_token_text(text):
            index = index_for_token(chunk)
            if index is None:
                out.append(chunk)
            else:
                out.append(token_for_index(remap[index]))
        rewritten = "".join(out)
    return rewritten, [media[index] for index in order]


def write_v1_document(
    path: str | os.PathLike[str],
    text: str,
    media: Sequence[MediaItem],
    *,
    text_format: str = "text/markdown",
    atomic: bool = True,
    include_orphans: bool = False,
    allow_empty: bool = False,
) -> Path:
    """Write a v1 document: text with PUA tokens and media in canonical order.

    Repeated token scalars reference one MEDIA packet.  Unreferenced media is
    only written when ``include_orphans`` is true (the resource-pool editor
    keeps such items).  The normal compact save should leave it false.
    """
    destination = Path(path)
    text, media = _v1_canonical_document(
        text, media, include_orphans=include_orphans
    )
    specs = _v1_specs(
        text,
        media,
        text_format=text_format,
        include_orphans=include_orphans,
        allow_empty=allow_empty,
    )
    mimes: list[bytes] = []
    titles: list[bytes] = []
    roles: list[bytes] = []
    metas: list[bytes] = []
    payloads: list[_V1Payload] = []
    metadata_size = 0
    for spec in specs:
        mime = str(spec["mime"]).encode("utf-8")
        title = str(spec["title"]).encode("utf-8")
        role = str(spec["role"]).encode("utf-8")
        meta = str(spec["meta"]).encode("utf-8")
        payload = spec["payload"]
        if not isinstance(payload, _V1Payload):
            raise TypeError("v1 payload is not a _V1Payload")
        if len(mime) > 0xFFFF or len(title) > 0xFFFF or len(meta) > 0xFFFF:
            raise MultaeError("v1 packet string is too long")
        if len(role) > 0xFF:
            raise MultaeError("v1 role is too long")
        mimes.append(mime)
        titles.append(title)
        roles.append(role)
        metas.append(meta)
        payloads.append(payload)
        metadata_size += PACKET_V1_STRUCT.size + len(mime) + len(title) + len(role) + len(meta)

    payload_offset = HEADER_SIZE + metadata_size
    cursor = payload_offset
    headers: list[bytes] = []
    for index, spec in enumerate(specs):
        payload = payloads[index]
        headers.append(
            PACKET_V1_STRUCT.pack(
                int(spec["kind"]),
                0,
                PACKET_V1_STRUCT.size,
                len(mimes[index]),
                len(titles[index]),
                len(roles[index]),
                len(metas[index]),
                0,
                cursor,
                payload.length,
                payload.crc32,
            )
        )
        cursor += payload.length
    metadata = b"".join(
        header + mimes[index] + titles[index] + roles[index] + metas[index]
        for index, header in enumerate(headers)
    )
    header_zero = HEADER_V1_STRUCT.pack(
        MAGIC,
        VERSION_V1,
        0,
        HEADER_SIZE,
        len(specs),
        HEADER_SIZE,
        payload_offset,
        0,
    )
    crc_header = bytearray(header_zero)
    crc_header[HEADER_V1_CRC_OFFSET : HEADER_V1_CRC_OFFSET + 4] = b"\0\0\0\0"
    header_crc = zlib.crc32(bytes(crc_header) + metadata) & 0xFFFFFFFF
    header = HEADER_V1_STRUCT.pack(
        MAGIC,
        VERSION_V1,
        0,
        HEADER_SIZE,
        len(specs),
        HEADER_SIZE,
        payload_offset,
        header_crc,
    )

    handle, temp_path, mode = _atomic_target(destination, atomic=atomic)
    try:
        handle.write(header)
        handle.write(metadata)
        for payload in payloads:
            payload.write_to(handle)
        handle.flush()
        os.fsync(handle.fileno())
        handle.close()
        handle = None
        if temp_path is not None:
            os.chmod(temp_path, mode)
            os.replace(temp_path, destination)
            temp_path = None
        return destination
    except BaseException:
        if handle is not None:
            handle.close()
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass
        raise


def _v1_write_from_reader(
    path: str | os.PathLike[str],
    reader: MultaeReader,
    text: str,
    media: Sequence[MediaItem],
    *,
    text_format: str | None = None,
    atomic: bool = True,
    include_orphans: bool = True,
    packet_ids: Sequence[int] | None = None,
) -> Path:
    if packet_ids is None:
        packet_ids = _v1_media_ids(reader)
    # ``text`` is presentation syntax; convert it to PUA tokens and transfer
    # any per-token metadata into the media items.
    metas: dict[int, str] = {}
    for match in _PRESENTATION_TOKEN_RE.finditer(text):
        packet_id = int(match.group(1))
        if match.group(2):
            metas[packet_id] = match.group(2)
    pua = presentation_to_tokens(text, packet_ids)
    media_list = list(media)
    for index, packet_id in enumerate(packet_ids):
        if packet_id in metas:
            meta = metas[packet_id]
            item = media_list[index]
            media_list[index] = MediaItem(
                data=item.data,
                source=item.source,
                mime=item.mime,
                title=item.title,
                role=item.role,
                meta=meta,
            )
    return write_v1_document(
        path,
        pua,
        media_list,
        text_format=text_format or reader._v1_text_format,
        atomic=atomic,
        include_orphans=include_orphans,
    )


def _v1_replace_packet(
    path: str | os.PathLike[str],
    reader: MultaeReader,
    packet_id: int,
    *,
    data: bytes | bytearray | memoryview | None,
    source: str | os.PathLike[str] | None,
    format: str | None,
    role: str | None,
    flags: int | None,
    atomic: bool,
) -> Path:
    del flags  # v1 has no per-packet feature flags yet
    text, _metas = _v1_text_and_meta(reader)
    media = _v1_media_items(reader)
    if packet_id == 1:
        if data is None and source is None:
            raise ValueError("data or source is required")
        text = _v1_read_data(data, source).decode("utf-8")
        text_format = format or reader._v1_text_format
        return _v1_write_from_reader(
            path,
            reader,
            text,
            media,
            text_format=text_format,
            atomic=atomic,
            include_orphans=False,
        )
    if packet_id < 2 or packet_id > len(media) + 1:
        raise MultaeNotFoundError(f"packet {packet_id} not found")
    index = packet_id - 2
    old = media[index]
    media[index] = MediaItem(
        data=data,
        source=source,
        mime=format or old.mime,
        title=old.title,
        role=role or old.role,
        meta=old.meta,
    )
    return _v1_write_from_reader(
        path, reader, text, media, atomic=atomic, include_orphans=False
    )


def _v1_append_packet(
    path: str | os.PathLike[str],
    reader: MultaeReader,
    *,
    data: bytes | bytearray | memoryview | None,
    source: str | os.PathLike[str] | None,
    format: str,
    role: str,
    flags: int,
    atomic: bool,
) -> Path:
    del flags
    text, _metas = _v1_text_and_meta(reader)
    media = _v1_media_items(reader)
    if format.startswith("text/"):
        payload = _v1_read_data(data, source)
        try:
            text = text + payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MultaeFormatError("text packet is not UTF-8") from exc
        return _v1_write_from_reader(
            path, reader, text, media, text_format=format, atomic=atomic
        )
    media.append(
        MediaItem(data=data, source=source, mime=format, title="", role=role, meta="")
    )
    return _v1_write_from_reader(
        path, reader, text, media, atomic=atomic, include_orphans=True
    )


def _v1_delete_packet(
    path: str | os.PathLike[str],
    reader: MultaeReader,
    packet_id: int,
    *,
    atomic: bool,
) -> Path:
    text, _metas = _v1_text_and_meta(reader)
    media = _v1_media_items(reader)
    if packet_id == 1:
        return _v1_write_from_reader(
            path, reader, "", [], atomic=atomic, packet_ids=[]
        )
    if packet_id < 2 or packet_id > len(media) + 1:
        raise MultaeNotFoundError(f"packet {packet_id} not found")

    old_ids = _v1_media_ids(reader)
    del media[packet_id - 2]
    # Removing a media packet shifts every following presentation id down by
    # one.  Rewrite the anchors in the same pass; otherwise a token that used
    # to point at media 3 would silently address media 4 after deletion.
    new_ids: list[int] = []
    mapping: dict[int, int] = {}
    for old_id in old_ids:
        if old_id == packet_id:
            continue
        new_id = len(new_ids) + 2
        new_ids.append(new_id)
        mapping[old_id] = new_id

    def _renumber(match: re.Match[str]) -> str:
        old_id = int(match.group(1))
        new_id = mapping.get(old_id)
        if new_id is None:
            return ""
        meta = match.group(2)
        return f"{{{{multae:{new_id}{'|' + meta if meta else ''}}}}}"

    text = _PRESENTATION_TOKEN_RE.sub(_renumber, text)
    return _v1_write_from_reader(
        path,
        reader,
        text,
        media,
        atomic=atomic,
        include_orphans=False,
        packet_ids=new_ids,
    )


__all__ = [
    "DEFAULT_ROLE",
    "FORMAT_OCTET_STREAM",
    "MAGIC",
    "MultaeChecksumError",
    "MultaeError",
    "MultaeFormatError",
    "MultaeNotFoundError",
    "MultaeReader",
    "NewPacket",
    "PACKET_STRUCT",
    "PacketInfo",
    "STANDARD_ROLES",
    "VERSION",
    "VERSION_V1",
    "MediaItem",
    "TOKEN_BASE",
    "TOKEN_CAPACITY",
    "append_packet",
    "delete_packet",
    "replace_packet",
    "index_for_token",
    "iter_token_text",
    "presentation_to_tokens",
    "strip_tokens",
    "token_for_index",
    "tokens_to_presentation",
    "write_multae",
    "write_v1_document",
]
