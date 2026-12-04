"""Scheduling and streak rules for personal habits.

Internal dates are Gregorian ``datetime.date`` objects. Monthly boundaries and
month_day are interpreted in the Jalali calendar. Weekday API values use the
Persian week order: Saturday=0 through Friday=6.
"""

from datetime import date, timedelta

from .calendar_utils import jalali_month_days, jalali_months_between, jalali_to_gregorian, jalali_weekday

DEFAULT_DURATION_DAYS = 40
MAX_DURATION_DAYS = 730
OPEN_PROGRESS_TARGET_PERIODS = 40
OPEN_PERIOD_LOOKAHEAD_DAYS = 35


def challenge_end_date(start: date, duration_days: int | None) -> date | None:
    if duration_days is None:
        return None
    return start + timedelta(days=duration_days - 1)


def scheduled_periods(start: date, end: date, period_type: str, rule: dict):
    """Yield ``(window_start, window_end, due_dates)`` inclusive date windows.

    - daily: one period per calendar day.
    - weekly: one period per Persian week (Saturday-Friday), requiring every
      selected weekday in that week.
    - monthly: one period per Jalali month, due on month_day. If that day is
      beyond the month length, it is clamped to the month's last day.
    """
    if end < start:
        return

    if period_type == "daily":
        cursor = start
        while cursor <= end:
            yield cursor, cursor, (cursor,)
            cursor += timedelta(days=1)
        return

    if period_type == "weekly":
        weekdays = set(rule["weekdays"])
        first_week_start = start - timedelta(days=jalali_weekday(start))
        week_start = first_week_start
        while week_start <= end:
            week_end = week_start + timedelta(days=6)
            window_start = max(start, week_start)
            window_end = min(end, week_end)
            due_dates = tuple(
                window_start + timedelta(days=offset)
                for offset in range((window_end - window_start).days + 1)
                if jalali_weekday(window_start + timedelta(days=offset)) in weekdays
            )
            if due_dates:
                yield window_start, window_end, due_dates
            week_start += timedelta(days=7)
        return

    if period_type == "monthly":
        month_day = rule["month_day"]
        for jy, jm, month_start, month_end in jalali_months_between(start, end):
            window_start = max(start, month_start)
            window_end = min(end, month_end)
            actual_day = min(month_day, jalali_month_days(jy, jm))
            due_date = jalali_to_gregorian(jy, jm, actual_day)
            if window_start <= due_date <= window_end:
                yield window_start, window_end, (due_date,)
        return

    raise ValueError("Unsupported period_type.")


def due_dates_for_window(start: date, end: date, period_type: str, rule: dict) -> tuple[date, ...]:
    """Return the scheduled dates belonging to a stored HabitPeriod window."""
    for window_start, window_end, due_dates in scheduled_periods(start, end, period_type, rule):
        if window_start == start and window_end == end:
            return due_dates
    return ()


def successful(version, log) -> bool:
    if version.goal_type == "binary":
        return log.binary_value == version.binary_success
    if log.numeric_delta is None:
        return False
    if version.comparison == "gte":
        return log.numeric_delta >= version.target_value
    return log.numeric_delta <= version.target_value


def persian_week_start(day: date) -> date:
    return day - timedelta(days=jalali_weekday(day))


def streak(rows, today: date):
    """Rows: (first_due, last_due, success, policy, period_type).

    A streak counts successful scheduled periods: days for daily habits,
    weeks for weekly habits, and months for monthly habits. Flexible policy
    allows one missed daily period per Persian week without incrementing it.
    """
    current = best = 0
    used_rest_weeks = set()

    for first_due, last_due, is_success, policy, period_type in rows:
        if first_due > today:
            break
        if is_success:
            current += 1
            best = max(best, current)
            continue

        # The current interval is not a failure until its last scheduled date
        # has passed in the user's local calendar.
        if last_due < today:
            week_key = persian_week_start(last_due)
            if (
                policy == "flexible"
                and period_type == "daily"
                and current > 0
                and week_key not in used_rest_weeks
            ):
                used_rest_weeks.add(week_key)
            else:
                current = 0

    return current, best
