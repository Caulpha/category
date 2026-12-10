from __future__ import annotations

from category_app.mask import (
    MASK_MODE_DEFAULT,
    mask_outside_ranges,
    mask_range,
    normalize_mask_mode,
    normalize_mask_window,
)


def test_mask_window_up_and_down() -> None:
    assert mask_range(5, 20, "up", 3) == (2, 5)
    assert mask_range(5, 20, "down", 3) == (5, 8)
    assert mask_range(0, 20, "up", 3) == (0, 0)
    assert mask_range(19, 20, "down", 3) == (19, 19)


def test_mask_window_center_uses_half_on_both_sides() -> None:
    assert mask_range(10, 30, "center", 4) == (8, 12)
    assert mask_range(10, 30, "center", 5) == (7, 13)
    assert mask_range(0, 30, "center", 8) == (0, 4)


def test_mask_window_zero_keeps_only_the_cursor_line() -> None:
    for mode in ("up", "down", "center"):
        assert mask_range(7, 20, mode, 0) == (7, 7)


def test_mask_window_is_clamped_to_the_buffer() -> None:
    assert mask_range(2, 5, "up", 100) == (0, 2)
    assert mask_range(2, 5, "down", 100) == (2, 4)
    assert mask_range(2, 5, "center", 100) == (0, 4)
    assert mask_range(100, 5, "center", 1) == (3, 4)


def test_mask_outside_ranges_are_complementary() -> None:
    assert mask_outside_ranges(5, 20, "up", 3) == [(0, 1), (6, 19)]
    assert mask_outside_ranges(5, 20, "down", 3) == [(0, 4), (9, 19)]
    assert mask_outside_ranges(10, 20, "center", 4) == [
        (0, 7),
        (13, 19),
    ]
    assert mask_outside_ranges(0, 1, "center", 0) == []


def test_invalid_mask_mode_and_window_fall_back() -> None:
    assert normalize_mask_mode("sideways") == MASK_MODE_DEFAULT
    assert normalize_mask_mode("UP") == "up"
    assert normalize_mask_window("bad") == 6
    assert normalize_mask_window(-4) == 0
    assert normalize_mask_window(999) == 50
