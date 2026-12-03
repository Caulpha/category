"""Side-pane sizing keeps the center column usable."""

from __future__ import annotations

from category_app.shell import (
    CENTER_MIN_WIDTH,
    RIGHT_MIN_WIDTH,
    preferred_right_width,
)


def test_right_pane_keeps_requested_width_when_center_has_room():
    assert preferred_right_width(949, 380) == 380
    assert preferred_right_width(1269, 380) == 380


def test_right_pane_yields_before_center_minimum():
    # 869 - 560 leaves only 309 for the right pane.
    assert preferred_right_width(869, 380) == 309
    assert preferred_right_width(869, 300) == 300


def test_right_pane_has_a_floor_when_center_can_still_shrink():
    assert preferred_right_width(900, 200) == RIGHT_MIN_WIDTH
    assert preferred_right_width(700, 380) == RIGHT_MIN_WIDTH


def test_center_gets_everything_in_a_sub_minimum_window():
    assert preferred_right_width(CENTER_MIN_WIDTH - 20, 380) == CENTER_MIN_WIDTH - 20


def test_left_pane_yields_before_center_and_right_minimums():
    from category_app.shell import LEFT_DEFAULT_WIDTH, preferred_left_width

    # 1200 - 560 center - 300 right leaves 340 for the left pane.
    assert preferred_left_width(1200, 500) == 340
    assert preferred_left_width(1200, LEFT_DEFAULT_WIDTH) == LEFT_DEFAULT_WIDTH
    assert preferred_left_width(1400, 500) == 500
