"""Minimal reader/writer for the ``.multae`` v0 container.

The format is deliberately small: a fixed header, three metadata tables and
opaque packet payloads.  It does not interpret media formats; callers use the
packet MIME type to decide which viewer/editor should handle the content.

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
import stat
import struct
import tempfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator, Sequence

MAGIC = b"MULTAE\0\0"
VERSION = 1
HEADER_SIZE = 64
HEADER_CRC_OFFSET = 56

# magic, version, flags, header_size, format_count, role_count, packet_count,
# format_table_offset, role_table_offset, packet_table_offset, payload_offset,
# header_crc32, reserved
HEADER_STRUCT = struct.Struct("<8sHHIHHIQQQQII")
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
        try:
            self._parse()
        except BaseException:
            self._handle.close()
            raise

    def _parse(self) -> None:
        if self._file_size < HEADER_SIZE:
            raise MultaeFormatError("file is shorter than the header")
        raw_header = _read_at(self._handle, 0, HEADER_SIZE)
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

        if magic != MAGIC:
            raise MultaeFormatError("bad magic")
        if version != VERSION:
            raise MultaeFormatError(f"unsupported version {version}")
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
    "append_packet",
    "delete_packet",
    "replace_packet",
    "write_multae",
]
