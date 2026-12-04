"""Read-only ``.multae`` previews for the Tk frontend.

The GTK editor owns the full Multae resource-pool workflow.  Embedded media
editing is intentionally out of scope for the Windows/Tk frontend: it only
needs a safe, non-destructive view of a container, extracting its body
packets, turning media anchors into readable placeholders, and letting the
existing Markdown preview render the result.  No packet is ever written back.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from multae.core import (
    MultaeError,
    MultaeReader,
    VERSION_V1,
    index_for_token,
    iter_token_text,
)


class MultaePreviewError(ValueError):
    """Raised when a ``.multae`` container cannot be previewed."""


@dataclass(frozen=True)
class MediaInfo:
    """One media packet referenced by a container."""

    packet_id: int
    mime: str
    role: str


@dataclass(frozen=True)
class MultaePreview:
    """A read-only view of a container."""

    text: str
    media: tuple[MediaInfo, ...]
    version: int


_ANCHOR_RE = re.compile(r"\{\{multae:(\d+)(?:\|[^{}]*)?\}\}")


def _media_label(mime: str) -> str:
    if mime.startswith("image/"):
        return "图片"
    if mime.startswith("video/"):
        return "视频"
    if mime.startswith("audio/"):
        return "音频"
    if mime == "application/pdf":
        return "PDF"
    if mime.startswith("text/"):
        return "文本"
    return "附件"


def _anchors_to_text(text: str, media_by_id: dict[int, MediaInfo]) -> str:
    """Replace presentation anchors with readable, non-link placeholders."""

    def replace(match: re.Match[str]) -> str:
        packet_id = int(match.group(1))
        media = media_by_id.get(packet_id)
        if media is None:
            return "［媒体缺失］"
        return f"［{_media_label(media.mime)} #{packet_id}］"

    return _ANCHOR_RE.sub(replace, text)


def _tokens_to_anchors(text: str, media_ids: list[int]) -> str:
    """Convert v1 PUA tokens in a v0 body to presentation anchors."""
    parts: list[str] = []
    for chunk in iter_token_text(text):
        index = index_for_token(chunk)
        if index is None:
            parts.append(chunk)
        elif index < len(media_ids):
            parts.append("{{multae:" + str(media_ids[index]) + "}}")
        else:
            parts.append("［媒体缺失］")
    return "".join(parts)


def read_multae_preview(path: str | Path) -> MultaePreview:
    """Read *path* into a Markdown preview without modifying the container."""
    source = Path(path)
    try:
        with MultaeReader(source) as reader:
            if reader.version == VERSION_V1:
                media_packets = [p for p in reader.packets if p.packet_id != 1]
                body = (
                    reader.read_packet(1).decode("utf-8")
                    if reader.packets
                    else ""
                )
            else:
                text_parts: list[str] = []
                media_packets = []
                for packet in reader.packets:
                    mime = reader.format_of(packet)
                    role = reader.role_of(packet)
                    if mime.startswith("text/") and role in {"body", "caption", "text"}:
                        text_parts.append(
                            reader.read_packet(packet.packet_id).decode("utf-8")
                        )
                    else:
                        media_packets.append(packet)
                body = _tokens_to_anchors(
                    "".join(text_parts),
                    [packet.packet_id for packet in media_packets],
                )
            media = tuple(
                MediaInfo(
                    packet_id=packet.packet_id,
                    mime=reader.format_of(packet),
                    role=reader.role_of(packet),
                )
                for packet in media_packets
            )
            text = _anchors_to_text(body, {item.packet_id: item for item in media})
            return MultaePreview(text=text, media=media, version=reader.version)
    except (OSError, MultaeError, UnicodeDecodeError) as exc:
        raise MultaePreviewError(f"无法读取 {source.name}：{exc}") from exc


def read_multae_media(path: Path, packet_id: int) -> bytes:
    """Read one media packet without exposing the rest of the container."""
    with MultaeReader(Path(path)) as reader:
        for packet in reader.packets:
            if packet.packet_id == packet_id:
                return reader.read_packet(packet_id)
    raise MultaePreviewError(f"媒体 {packet_id} 不存在")
