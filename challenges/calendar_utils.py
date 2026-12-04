"""Persian (Jalali) calendar helpers.

The database stores Gregorian ``date`` values. The REST API accepts and returns
Jalali dates in YYYY-MM-DD format. This module keeps the conversion explicit
and has no third-party dependency.

The conversion is the Jalaali calendar algorithm (break-year method), valid
for Jalali years -61 through 3177.
"""

from __future__ import annotations

import re
from datetime import date


_BREAKS = [
    -61, 9, 38, 199, 426, 686, 756, 818, 1111, 1181, 1210,
    1635, 2060, 2097, 2192, 2262, 2324, 2394, 2456, 3178,
]

_DIGIT_TRANSLATION = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)


def _div(a: int, b: int) -> int:
    """Integer division truncated toward zero (same as the reference algo)."""
    return int(a / b)


def _mod(a: int, b: int) -> int:
    return a - _div(a, b) * b


def _jal_cal(jy: int) -> tuple[int, int, int]:
    if jy < _BREAKS[0] or jy >= _BREAKS[-1]:
        raise ValueError("Jalali year is outside the supported range.")

    gy = jy + 621
    leap_j = -14
    jp = _BREAKS[0]
    jump = 0

    for jm in _BREAKS[1:]:
        jump = jm - jp
        if jy < jm:
            break
        leap_j += _div(jump, 33) * 8 + _div(_mod(jump, 33), 4)
        jp = jm

    n = jy - jp
    leap_j += _div(n, 33) * 8 + _div(_mod(n, 33) + 3, 4)
    if _mod(jump, 33) == 4 and jump - n == 4:
        leap_j += 1

    leap_g = _div(gy, 4) - _div((_div(gy, 100) + 1) * 3, 4) - 150
    march = 20 + leap_j - leap_g

    if jump - n < 6:
        n = n - jump + _div(jump + 4, 33) * 33

    leap = _mod(_mod(n + 1, 33) - 1, 4)
    if leap == -1:
        leap = 4

    return gy, march, leap


def _gregorian_to_jdn(gy: int, gm: int, gd: int) -> int:
    d = (
        _div((gy + _div(gm - 8, 6) + 100100) * 1461, 4)
        + _div(153 * _mod(gm + 9, 12) + 2, 5)
        + gd
        - 34840408
    )
    d = d - _div(_div(gy + 100100 + _div(gm - 8, 6), 100) * 3, 4) + 752
    return d


def _jdn_to_gregorian(jdn: int) -> date:
    j = 4 * jdn + 139361631
    j = j + _div(_div(4 * jdn + 183187720, 146097) * 3, 4) * 4 - 3908
    i = _div(_mod(j, 1461), 4) * 5 + 308
    gd = _div(_mod(i, 153), 5) + 1
    gm = _mod(_div(i, 153), 12) + 1
    gy = _div(j, 1461) - 100100 + _div(8 - gm, 6)
    return date(gy, gm, gd)


def _jalali_to_jdn(jy: int, jm: int, jd: int) -> int:
    gy, march, _leap = _jal_cal(jy)
    return (
        _gregorian_to_jdn(gy, 3, march)
        + (jm - 1) * 31
        - _div(jm, 7) * (jm - 7)
        + jd
        - 1
    )


def gregorian_to_jalali(value: date) -> tuple[int, int, int]:
    """Convert a Gregorian date to ``(jy, jm, jd)``."""
    jdn = _gregorian_to_jdn(value.year, value.month, value.day)
    gy = _jdn_to_gregorian(jdn).year
    jy = gy - 621
    _gy, march, leap = _jal_cal(jy)
    first_farvardin = _gregorian_to_jdn(_gy, 3, march)
    k = jdn - first_farvardin

    if k >= 0:
        if k <= 185:
            jm = 1 + _div(k, 31)
            jd = _mod(k, 31) + 1
            return jy, jm, jd
        k -= 186
    else:
        jy -= 1
        k += 179
        if leap == 1:
            k += 1

    jm = 7 + _div(k, 30)
    jd = _mod(k, 30) + 1
    return jy, jm, jd


def jalali_month_days(jy: int, jm: int) -> int:
    """Return the actual number of days in a Jalali month."""
    if not 1 <= jm <= 12:
        raise ValueError("Jalali month must be between 1 and 12.")
    current = _jalali_to_jdn(jy, jm, 1)
    if jm == 12:
        following = _jalali_to_jdn(jy + 1, 1, 1)
    else:
        following = _jalali_to_jdn(jy, jm + 1, 1)
    return following - current


def jalali_to_gregorian(jy: int, jm: int, jd: int) -> date:
    """Convert a Jalali date to a Gregorian ``date``; invalid dates are rejected."""
    if not 1 <= jm <= 12:
        raise ValueError("Jalali month must be between 1 and 12.")
    if not 1 <= jd <= jalali_month_days(jy, jm):
        raise ValueError("Invalid day for the selected Jalali month.")
    return _jdn_to_gregorian(_jalali_to_jdn(jy, jm, jd))


def parse_jalali_date(value: str | date) -> date:
    """Parse an API Jalali YYYY-MM-DD value and return a Gregorian date.

    Persian and Arabic-Indic digits are accepted. A Python ``date`` is treated
    as an already-converted internal value (useful for PATCH merging).
    """
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise ValueError("Date must be a Jalali YYYY-MM-DD string.")

    normalized = value.translate(_DIGIT_TRANSLATION).strip()
    match = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", normalized)
    if not match:
        raise ValueError("Date must use Jalali YYYY-MM-DD format.")

    jy, jm, jd = (int(part) for part in match.groups())
    return jalali_to_gregorian(jy, jm, jd)


def format_jalali_date(value: date | None) -> str | None:
    """Format an internal Gregorian date as Jalali YYYY-MM-DD."""
    if value is None:
        return None
    jy, jm, jd = gregorian_to_jalali(value)
    return f"{jy:04d}-{jm:02d}-{jd:02d}"


def jalali_weekday(value: date) -> int:
    """Saturday=0, Sunday=1, Monday=2, ..., Friday=6."""
    return (value.weekday() + 2) % 7


def jalali_months_between(start: date, end: date):
    """Yield (year, month, Gregorian month-start, Gregorian month-end)."""
    if end < start:
        return

    jy, jm, _jd = gregorian_to_jalali(start)
    while True:
        month_start = jalali_to_gregorian(jy, jm, 1)
        if jm == 12:
            next_year, next_month = jy + 1, 1
        else:
            next_year, next_month = jy, jm + 1
        next_month_start = jalali_to_gregorian(next_year, next_month, 1)
        month_end = date.fromordinal(next_month_start.toordinal() - 1)

        if month_start > end:
            break
        yield jy, jm, month_start, month_end

        jy, jm = next_year, next_month
