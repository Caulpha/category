"""Mask-mode geometry and configuration constants.

The editor mask is a reading aid: everything outside a small window around
the cursor is painted over with a solid colour.  This module is deliberately
free of GTK imports so the interval maths can be tested without a display.
"""

from __future__ import annotations

MASK_MODES = ("up", "down", "center")
MASK_MODE_LABELS = {
    "up": "向上遮罩",
    "down": "向下遮罩",
    "center": "居中遮罩",
}
MASK_MODE_DEFAULT = "center"
MASK_WINDOW_MIN = 0
MASK_WINDOW_MAX = 50
MASK_WINDOW_DEFAULT = 6
MASK_COLOR_DEFAULT = "#3f3f46"
MASK_DEFAULT_ENABLED = False


def normalize_mask_mode(value: object) -> str:
    """Return one of :data:`MASK_MODES`, falling back to the default."""
    mode = str(value or "").strip().lower()
    return mode if mode in MASK_MODES else MASK_MODE_DEFAULT


def normalize_mask_window(value: object) -> int:
    """Clamp the mask window size to the supported range."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return MASK_WINDOW_DEFAULT
    return max(MASK_WINDOW_MIN, min(MASK_WINDOW_MAX, number))


def mask_range(
    cursor_line: int,
    line_count: int,
    mode: str,
    window: int,
) -> tuple[int, int] | None:
    """Return the inclusive logical-line window around ``cursor_line``.

    ``line_count`` is the number of logical lines in the buffer.  ``None`` is
    returned for an empty buffer.  The returned interval is always clamped to
    the buffer, so the cursor line is always inside it.
    """
    if line_count <= 0:
        return None
    cursor = max(0, min(int(cursor_line), line_count - 1))
    size = normalize_mask_window(window)
    mode = normalize_mask_mode(mode)
    if mode == "up":
        start = cursor - size
        end = cursor
    elif mode == "down":
        start = cursor
        end = cursor + size
    else:
        radius = (size + 1) // 2
        start = cursor - radius
        end = cursor + radius
    return max(0, start), min(line_count - 1, end)


def mask_outside_ranges(
    cursor_line: int,
    line_count: int,
    mode: str,
    window: int,
) -> list[tuple[int, int]]:
    """Return the logical-line ranges that should be painted over."""
    visible = mask_range(cursor_line, line_count, mode, window)
    if visible is None:
        return []
    start, end = visible
    ranges: list[tuple[int, int]] = []
    if start > 0:
        ranges.append((0, start - 1))
    if end < line_count - 1:
        ranges.append((end + 1, line_count - 1))
    return ranges
