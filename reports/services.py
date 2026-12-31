from datetime import timedelta
from math import ceil
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Prefetch
from django.utils import timezone
from rest_framework.exceptions import NotFound

from challenges.calendar_utils import (
    format_jalali_date,
    gregorian_to_jalali,
    jalali_month_days,
    jalali_months_between,
    jalali_to_gregorian,
)
from challenges.models import ChallengeVersion, HabitPeriod, Participation
from challenges.scheduling import (
    due_dates_for_window,
    persian_week_start,
    streak,
    successful,
)
from challenges.services import ensure_periods, period_dates, period_outcome
from groups.services import ensure_member_periods


WEEKDAY_NAMES = ("شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه")
PERSIAN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
STREAK_UNITS = {"daily": "روز", "weekly": "هفته", "monthly": "ماه"}


def _fa_number(value):
    return str(value).translate(PERSIAN_DIGITS)


def _user_zone(user):
    try:
        return ZoneInfo(user.timezone or "UTC")
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        return ZoneInfo("UTC")


def _month_bounds(anchor):
    _year, _month, start, end = next(jalali_months_between(anchor, anchor))
    return start, end


def _range_bounds(period, anchor):
    if period == "daily":
        return anchor, anchor
    if period == "weekly":
        start = persian_week_start(anchor)
        return start, start + timedelta(days=6)
    return _month_bounds(anchor)


def _shift_anchor(anchor, period, amount):
    if period == "daily":
        return anchor + timedelta(days=amount)
    if period == "weekly":
        return anchor + timedelta(days=7 * amount)

    year, month, day = gregorian_to_jalali(anchor)
    month_index = year * 12 + (month - 1) + amount
    next_year, month_zero_based = divmod(month_index, 12)
    next_month = month_zero_based + 1
    next_day = min(day, jalali_month_days(next_year, next_month))
    return jalali_to_gregorian(next_year, next_month, next_day)


def _load_user_participations(user):
    """Load only the authenticated user's participations and prepare active schedules."""
    version_prefetch = Prefetch(
        "challenge__versions",
        queryset=ChallengeVersion.objects.order_by("-version_no"),
        to_attr="_report_versions",
    )
    initial = list(
        Participation.objects.filter(user=user)
        .select_related("challenge")
        .prefetch_related(version_prefetch)
    )

    for participation in initial:
        challenge = participation.challenge
        versions = getattr(challenge, "_report_versions", [])
        if (
            not versions
            or participation.status != "active"
            or challenge.status != "active"
        ):
            continue

        version = versions[0]
        if challenge.visibility == "group":
            ensure_member_periods(participation, version)
        else:
            ensure_periods(participation, version)

    return list(
        Participation.objects.filter(user=user)
        .select_related("challenge")
        .prefetch_related(
            Prefetch(
                "challenge__versions",
                queryset=ChallengeVersion.objects.order_by("-version_no"),
                to_attr="_report_versions",
            ),
            Prefetch(
                "periods",
                queryset=(
                    HabitPeriod.objects.select_related("version")
                    .prefetch_related("logs")
                    .order_by("starts_at")
                ),
                to_attr="_report_periods",
            ),
        )
    )


def _latest_version(participation):
    versions = getattr(participation.challenge, "_report_versions", [])
    return versions[0] if versions else None


def _habit_option(participation):
    challenge = participation.challenge
    version = _latest_version(participation)
    if version is None:
        return None
    return {
        "id": challenge.pk,
        "title": challenge.title,
        "habit_kind": challenge.habit_kind,
        "goal_type": version.goal_type,
        "period_type": version.period_type,
        "visibility": challenge.visibility,
        "challenge_status": challenge.status,
        "participation_status": participation.status,
    }


def _matches_filters(participation, filters):
    challenge = participation.challenge
    version = _latest_version(participation)
    if version is None:
        return False
    if filters.get("habit_id") is not None and challenge.pk != filters["habit_id"]:
        return False
    if filters.get("habit_kind", "all") != "all" and challenge.habit_kind != filters["habit_kind"]:
        return False
    if filters.get("goal_type", "all") != "all" and version.goal_type != filters["goal_type"]:
        return False
    if filters.get("visibility", "all") != "all" and challenge.visibility != filters["visibility"]:
        return False
    return True


def _streak_for_participation(participation):
    rows = []
    periods = getattr(participation, "_report_periods", [])
    latest_version = _latest_version(participation)
    if latest_version is None:
        return 0, 0

    try:
        zone = ZoneInfo(latest_version.timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        zone = ZoneInfo("UTC")
    today = timezone.localdate(timezone=zone)

    for period in periods:
        first_due, last_due, is_success, _logs, _due_dates = period_outcome(period, today)
        if first_due is not None and first_due <= today:
            rows.append(
                (
                    first_due,
                    last_due,
                    is_success,
                    period.version.streak_policy,
                    period.version.period_type,
                )
            )

    return streak(rows, today)


def _event_status(period, day, logs_by_date):
    log = logs_by_date.get(day)
    if log is not None:
        return "success" if successful(period.version, log) else "failure"

    try:
        zone = ZoneInfo(period.version.timezone)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        zone = ZoneInfo("UTC")
    today = timezone.localdate(timezone=zone)
    return "failure" if day < today else "pending"


def _empty_counts():
    return {"success": 0, "failure": 0, "pending": 0}


def build_growth_report(user, filters):
    """Build a live report from Challenge, HabitPeriod, and HabitLog records."""
    user_zone = _user_zone(user)
    custom_range = filters.get("start_date") is not None

    if custom_range:
        range_start = filters["start_date"]
        range_end = filters["end_date"]
        # In custom-range mode, "date" is represented by the range end.
        # The actual inclusive bounds are always available in the "range" object.
        anchor = range_end
        period_type = "custom"
    else:
        anchor = filters.get("date") or timezone.localdate(timezone=user_zone)
        period_type = filters.get("period", "weekly")
        range_start, range_end = _range_bounds(period_type, anchor)

    participations = _load_user_participations(user)
    options = [option for p in participations if (option := _habit_option(p)) is not None]

    if filters.get("habit_id") is not None and not any(
        option["id"] == filters["habit_id"] for option in options
    ):
        raise NotFound("عادت موردنظر یافت نشد.")

    selected = [p for p in participations if _matches_filters(p, filters)]
    selected_options = {
        p.pk: _habit_option(p)
        for p in selected
        if _habit_option(p) is not None
    }

    habit_stats = {}
    events_by_date = {}
    current_candidates = []
    best_candidates = []

    for participation in selected:
        challenge = participation.challenge
        option = selected_options.get(participation.pk)
        if option is None:
            continue

        current_streak, best_streak = _streak_for_participation(participation)
        latest_version = _latest_version(participation)
        streak_unit = STREAK_UNITS.get(latest_version.period_type, "روز")
        habit_stats[participation.pk] = {
            **option,
            "success_count": 0,
            "failure_count": 0,
            "pending_count": 0,
            "due_count": 0,
            "current_streak": current_streak,
            "best_streak": best_streak,
            "streak_unit": streak_unit,
        }

        if current_streak:
            current_candidates.append({
                "value": current_streak,
                "unit": streak_unit,
                "habit_id": challenge.pk,
                "habit_title": challenge.title,
            })
        if best_streak:
            best_candidates.append({
                "value": best_streak,
                "unit": streak_unit,
                "habit_id": challenge.pk,
                "habit_title": challenge.title,
            })

        for habit_period in getattr(participation, "_report_periods", []):
            start, end = period_dates(habit_period)
            due_dates = due_dates_for_window(
                start,
                end,
                habit_period.version.period_type,
                habit_period.version.schedule_rule,
            )
            logs_by_date = {log.local_date: log for log in habit_period.logs.all()}

            for due_day in due_dates:
                if due_day < range_start or due_day > range_end:
                    continue

                status = _event_status(habit_period, due_day, logs_by_date)
                stats = habit_stats[participation.pk]
                stats[f"{status}_count"] += 1
                stats["due_count"] += 1
                events_by_date.setdefault(due_day, []).append(
                    {"participation_id": participation.pk, "status": status}
                )

    total_success = sum(item["success_count"] for item in habit_stats.values())
    total_failure = sum(item["failure_count"] for item in habit_stats.values())
    total_pending = sum(item["pending_count"] for item in habit_stats.values())
    total_due = total_success + total_failure + total_pending
    finalized = total_success + total_failure
    success_rate = round((total_success / finalized) * 100, 1) if finalized else 0

    for item in habit_stats.values():
        finalized_for_habit = item["success_count"] + item["failure_count"]
        item["success_rate"] = (
            round(item["success_count"] / finalized_for_habit * 100, 1)
            if finalized_for_habit
            else 0
        )

    active_habits = sum(
        1
        for p in selected
        if p.status == "active" and p.challenge.status == "active"
    )
    completed_habits = sum(1 for p in selected if p.status == "completed")

    chart_points = []
    if period_type == "custom":
        day = range_start
        while day <= range_end:
            counts = _empty_counts()
            for event in events_by_date.get(day, []):
                counts[event["status"]] += 1

            jalali_date = format_jalali_date(day)
            weekday = WEEKDAY_NAMES[(day.weekday() + 2) % 7]
            chart_points.append({
                "key": jalali_date,
                "label": jalali_date,
                "date": jalali_date,
                "weekday": weekday,
                **counts,
            })
            day += timedelta(days=1)
        chart_axis = "days"
    elif period_type == "daily":
        for participation in selected:
            option = selected_options.get(participation.pk)
            if option is None:
                continue
            counts = _empty_counts()
            for event in events_by_date.get(anchor, []):
                if event["participation_id"] == participation.pk:
                    counts[event["status"]] += 1
            chart_points.append({
                "key": str(participation.challenge_id),
                "label": participation.challenge.title,
                **counts,
            })
        chart_axis = "habits"
    elif period_type == "weekly":
        for offset in range(7):
            day = range_start + timedelta(days=offset)
            counts = _empty_counts()
            for event in events_by_date.get(day, []):
                counts[event["status"]] += 1
            weekday = WEEKDAY_NAMES[(day.weekday() + 2) % 7]
            jalali_day = gregorian_to_jalali(day)[2]
            chart_points.append({
                "key": format_jalali_date(day),
                "label": f"{weekday} {_fa_number(jalali_day)}",
                "date": format_jalali_date(day),
                **counts,
            })
        chart_axis = "days"
    else:
        number_of_weeks = ceil(((range_end - range_start).days + 1) / 7)
        for index in range(number_of_weeks):
            bucket_start = range_start + timedelta(days=index * 7)
            bucket_end = min(range_end, bucket_start + timedelta(days=6))
            counts = _empty_counts()
            day = bucket_start
            while day <= bucket_end:
                for event in events_by_date.get(day, []):
                    counts[event["status"]] += 1
                day += timedelta(days=1)
            chart_points.append({
                "key": f"week-{index + 1}",
                "label": f"هفته {_fa_number(index + 1)}",
                "start_date": format_jalali_date(bucket_start),
                "end_date": format_jalali_date(bucket_end),
                **counts,
            })
        chart_axis = "weeks"

    current_streak = max(current_candidates, key=lambda item: item["value"], default={
        "value": 0, "unit": "روز", "habit_id": None, "habit_title": None,
    })
    best_streak = max(best_candidates, key=lambda item: item["value"], default={
        "value": 0, "unit": "روز", "habit_id": None, "habit_title": None,
    })

    if custom_range:
        range_length = (range_end - range_start).days + 1
        previous_start = range_start - timedelta(days=range_length)
        previous_end = range_start - timedelta(days=1)
        next_start = range_end + timedelta(days=1)
        next_end = next_start + timedelta(days=range_length - 1)
        previous_anchor = previous_start
        next_anchor = next_start
    else:
        previous_anchor = _shift_anchor(anchor, period_type, -1)
        next_anchor = _shift_anchor(anchor, period_type, 1)

    range_data = {
        "start_date": format_jalali_date(range_start),
        "end_date": format_jalali_date(range_end),
        "timezone": str(user_zone),
        "previous_date": format_jalali_date(previous_anchor),
        "next_date": format_jalali_date(next_anchor),
    }
    if custom_range:
        range_data.update({
            "previous_start_date": format_jalali_date(previous_start),
            "previous_end_date": format_jalali_date(previous_end),
            "next_start_date": format_jalali_date(next_start),
            "next_end_date": format_jalali_date(next_end),
        })

    return {
        "period": period_type,
        "date": format_jalali_date(anchor),
        "range": range_data,
        "filters": {
            "habit_id": filters.get("habit_id"),
            "habit_kind": filters.get("habit_kind", "all"),
            "goal_type": filters.get("goal_type", "all"),
            "visibility": filters.get("visibility", "all"),
        },
        "options": {
            "habits": options,
            "habit_kinds": ["positive", "negative"],
            "goal_types": ["time", "count", "binary"],
            "visibilities": ["personal", "group"],
        },
        "summary": {
            "success_rate": success_rate,
            "success_count": total_success,
            "failure_count": total_failure,
            "pending_count": total_pending,
            "due_count": total_due,
            "active_habits": active_habits,
            "completed_habits": completed_habits,
            "total_habits": len(selected),
            "current_streak": current_streak,
            "best_streak": best_streak,
        },
        "chart": {
            "axis": chart_axis,
            "series": [
                {"key": "success", "label": "انجام‌شده"},
                {"key": "failure", "label": "انجام‌نشده"},
            ],
            "points": chart_points,
        },
        "habits": list(habit_stats.values()),
    }
