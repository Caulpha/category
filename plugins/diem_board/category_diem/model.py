"""Shared vocabulary for Diem's summaries and tags."""

from __future__ import annotations

from typing import Final

SUMMARY_KINDS: Final = ("event", "thought", "feeling")
SUMMARY_KIND_LABELS: Final = {
    "event": "事件",
    "thought": "想法",
    "feeling": "感受",
}

TAG_CATEGORIES: Final = (
    "event",
    "thought",
    "feeling",
    "interpersonal",
    "theme",
)
TAG_CATEGORY_LABELS: Final = {
    "event": "事件",
    "thought": "想法",
    "feeling": "感受",
    "interpersonal": "人际关系",
    "theme": "主题",
}

CONFIRM_STATES: Final = ("pending", "confirmed")


class DiaryValidationError(ValueError):
    """Raised when a summary or tag value is outside the supported vocabulary."""


class DiaryInvariantError(RuntimeError):
    """Raised when an edit would leave a diary or summary without a child item."""


def normalize_summary_kind(value: object | None, default: str = "event") -> str:
    candidate = default if value is None else str(value).strip().lower()
    if candidate not in SUMMARY_KINDS:
        raise DiaryValidationError(f"不支持的总结类型：{value}")
    return candidate


def normalize_tag_category(value: object | None, default: str = "theme") -> str:
    candidate = default if value is None else str(value).strip().lower()
    if candidate not in TAG_CATEGORIES:
        raise DiaryValidationError(f"不支持的 tag 分类：{value}")
    return candidate


def normalize_state(value: object | None, default: str = "pending") -> str:
    candidate = default if value is None else str(value).strip().lower()
    if candidate not in CONFIRM_STATES:
        raise DiaryValidationError(f"不支持的确认状态：{value}")
    return candidate


def normalize_clock_time(value: object | None) -> str:
    """Return an all-day marker or a zero-padded ``HH:MM`` time."""

    if value is None:
        return ""
    text = str(value).strip().replace("：", ":")
    if not text:
        return ""
    parts = text.split(":")
    if (
        len(parts) != 2
        or not parts[0].isdigit()
        or len(parts[1]) != 2
        or not parts[1].isdigit()
    ):
        raise DiaryValidationError(f"时间格式应为 HH:MM：{value}")
    hour = int(parts[0])
    minute = int(parts[1])
    if hour > 23 or minute > 59:
        raise DiaryValidationError(f"时间格式应为 HH:MM：{value}")
    return f"{hour:02d}:{minute:02d}"


__all__ = [
    "CONFIRM_STATES",
    "DiaryInvariantError",
    "DiaryValidationError",
    "SUMMARY_KINDS",
    "SUMMARY_KIND_LABELS",
    "TAG_CATEGORIES",
    "TAG_CATEGORY_LABELS",
    "normalize_clock_time",
    "normalize_state",
    "normalize_summary_kind",
    "normalize_tag_category",
]
