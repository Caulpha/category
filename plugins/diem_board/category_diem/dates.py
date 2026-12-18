"""Date helpers for Diem's month calendar."""

from __future__ import annotations

from datetime import date, timedelta

WEEKDAY_NAMES = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
WEEKDAY_SHORT = ("一", "二", "三", "四", "五", "六", "日")


def weekday_name(day: date) -> str:
    """Return the full Chinese weekday name for *day*."""

    return WEEKDAY_NAMES[day.weekday()]


def month_start(day: date) -> date:
    """Return the first day of *day*'s month."""

    return day.replace(day=1)


def shift_month(month: date, delta: int) -> date:
    """Return the first day of a month shifted by *delta* months."""

    base = month.replace(day=1)
    total = base.year * 12 + (base.month - 1) + delta
    year, month_index = divmod(total, 12)
    return date(year, month_index + 1, 1)


def month_grid(month: date) -> list[date]:
    """Return six Monday-first weeks covering *month*."""

    first = month.replace(day=1)
    start = first - timedelta(days=first.weekday())
    return [start + timedelta(days=offset) for offset in range(42)]


def last_year_today(day: date) -> date:
    """Return the same calendar day one year earlier.

    February 29 falls back to February 28 when the previous year is not a leap
    year, matching how the rest of the calendar treats a missing day.
    """

    try:
        return day.replace(year=day.year - 1)
    except ValueError:
        return date(day.year - 1, 2, 28)


__all__ = [
    "WEEKDAY_SHORT",
    "WEEKDAY_NAMES",
    "last_year_today",
    "month_grid",
    "month_start",
    "shift_month",
    "weekday_name",
]
