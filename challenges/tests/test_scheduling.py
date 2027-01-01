from datetime import date, timedelta
from types import SimpleNamespace

from challenges.calendar_utils import (
    format_jalali_date,
    jalali_month_days,
    jalali_to_gregorian,
    parse_jalali_date,
)
from challenges.scheduling import scheduled_periods, streak, successful


def test_known_jalali_gregorian_conversion():
    assert jalali_to_gregorian(1405, 9, 10) == date(2026, 12, 1)
    assert format_jalali_date(date(2026, 12, 1)) == "1405-09-10"
    assert parse_jalali_date("۱۴۰۵-۰۹-۱۰") == date(2026, 12, 1)


def test_month_lengths_and_31_clamping():
    assert jalali_month_days(1405, 9) == 30   # Azar
    assert jalali_month_days(1404, 12) == 29  # Esfand, non-leap
    assert jalali_month_days(1403, 12) == 30  # Esfand, leap

    start = jalali_to_gregorian(1405, 9, 1)
    end = jalali_to_gregorian(1405, 10, 1)
    periods = list(scheduled_periods(start, end, "monthly", {"month_day": 31}))
    assert periods[0][2] == (jalali_to_gregorian(1405, 9, 30),)

    esfand_start = jalali_to_gregorian(1404, 12, 1)
    esfand_end = jalali_to_gregorian(1405, 1, 1)
    esfand_periods = list(
        scheduled_periods(esfand_start, esfand_end, "monthly", {"month_day": 31})
    )
    assert esfand_periods[0][2] == (jalali_to_gregorian(1404, 12, 29),)


def test_daily_means_every_day_without_weekday_rule():
    start = jalali_to_gregorian(1405, 9, 10)
    end = start + timedelta(days=2)
    rows = list(scheduled_periods(start, end, "daily", {}))
    assert len(rows) == 3
    assert [row[2] for row in rows] == [(start,), (start + timedelta(days=1),), (end,)]


def test_weekly_selected_persian_weekdays():
    # 1405-09-10 is Tuesday. Persian weekday numbers: Sat=0, Tue=3.
    start = jalali_to_gregorian(1405, 9, 10)
    end = jalali_to_gregorian(1405, 9, 25)
    rows = list(scheduled_periods(start, end, "weekly", {"weekdays": [0, 3]}))
    assert rows[0][2] == (start,)
    assert rows[1][2] == (
        jalali_to_gregorian(1405, 9, 14),
        jalali_to_gregorian(1405, 9, 17),
    )


def test_monthly_one_day_per_jalali_month():
    start = jalali_to_gregorian(1405, 9, 1)
    end = jalali_to_gregorian(1405, 11, 1)
    rows = list(scheduled_periods(start, end, "monthly", {"month_day": 15}))
    assert [row[2][0] for row in rows] == [
        jalali_to_gregorian(1405, 9, 15),
        jalali_to_gregorian(1405, 10, 15),
    ]



def test_flexible_allows_one_consecutive_missed_period():
    start = jalali_to_gregorian(1405, 9, 10)
    dates = [start + timedelta(days=i) for i in range(5)]

    rows = [
        (day, day, ok, "flexible", "daily")
        for day, ok in zip(
            dates,
            [True, False, True, False, True]
        )
    ]

    current, best = streak(
        rows,
        dates[-1] + timedelta(days=1)
    )

    assert (current, best) == (3, 3)


def test_flexible_resets_after_two_consecutive_misses():
    start = jalali_to_gregorian(1405, 9, 10)
    dates = [start + timedelta(days=i) for i in range(5)]

    rows = [
        (day, day, ok, "flexible", "daily")
        for day, ok in zip(
            dates,
            [True, False, False, True, True]
        )
    ]

    current, best = streak(
        rows,
        dates[-1] + timedelta(days=1)
    )

    assert (current, best) == (2, 2)


def test_flexible_works_for_weekly_periods():
    start = jalali_to_gregorian(1405, 9, 10)

    rows = [
        (start, start + timedelta(days=4), True, "flexible", "weekly"),
        (start + timedelta(days=7), start + timedelta(days=11), False, "flexible", "weekly"),
        (start + timedelta(days=14), start + timedelta(days=18), True, "flexible", "weekly"),
    ]

    current, best = streak(
        rows,
        start + timedelta(days=22)
    )

    assert (current, best) == (2, 2)


def test_flexible_works_for_monthly_periods():
    start = jalali_to_gregorian(1405, 9, 10)

    rows = [
        (start, start, True, "flexible", "monthly"),
        (start + timedelta(days=30), start + timedelta(days=30), False, "flexible", "monthly"),
        (start + timedelta(days=60), start + timedelta(days=60), True, "flexible", "monthly"),
    ]

    current, best = streak(
        rows,
        start + timedelta(days=90)
    )

    assert (current, best) == (2, 2)



def test_open_week_period_is_not_failed_before_last_selected_day():
    monday = jalali_to_gregorian(1405, 9, 14)
    friday = jalali_to_gregorian(1405, 9, 18)
    rows = [(monday, friday, False, "strict", "weekly")]
    assert streak(rows, monday + timedelta(days=2)) == (0, 0)
    assert streak(rows, friday + timedelta(days=1)) == (0, 0)


def test_goal_semantics():
    version = SimpleNamespace(goal_type="count", comparison="lte", target_value=2)
    assert successful(version, SimpleNamespace(numeric_delta=0))
    assert not successful(version, SimpleNamespace(numeric_delta=3))
    version = SimpleNamespace(goal_type="binary", binary_success=False)
    assert successful(version, SimpleNamespace(binary_value=False))
    assert not successful(version, SimpleNamespace(binary_value=True))
