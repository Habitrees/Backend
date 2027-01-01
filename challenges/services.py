import unicodedata
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .calendar_utils import jalali_weekday
from .models import (
    Challenge,
    ChallengeVersion,
    HabitLog,
    HabitPeriod,
    Participation,
    PlantSpecies,
    Reminder,
    UserPlant,
)
from .scheduling import (
    OPEN_PERIOD_LOOKAHEAD_DAYS,
    OPEN_PROGRESS_TARGET_PERIODS,
    challenge_end_date,
    due_dates_for_window,
    scheduled_periods,
    streak,
    successful,
)

MAX_GARDEN_SLOTS = 5


def normalize_nickname(value):
    if not value:
        return ""
    value = unicodedata.normalize("NFKC", value).translate(str.maketrans({"ي": "ی", "ك": "ک"}))
    return " ".join(value.split()).casefold()


def day_start(day, zone):
    return datetime.combine(day, time.min, tzinfo=zone)


def plant_stage_from_progress(progress):
    """Five fixed plant stages derived from the habit progress percentage."""
    progress = max(0, min(100, int(progress or 0)))
    if progress >= 100:
        return {"stage_index": 5, "stage_code": "complete"}
    if progress >= 75:
        return {"stage_index": 4, "stage_code": "growing"}
    if progress >= 50:
        return {"stage_index": 3, "stage_code": "small_plant"}
    if progress >= 25:
        return {"stage_index": 2, "stage_code": "sprout"}
    return {"stage_index": 1, "stage_code": "seed"}


def local_today(version):
    return timezone.localdate(timezone=ZoneInfo(version.timezone))


def _period_generation_end(version, today=None):
    if version.duration_days is not None:
        return challenge_end_date(version.start_date, version.duration_days)
    today = today or local_today(version)
    anchor = max(today, version.start_date)
    return anchor + timedelta(days=OPEN_PERIOD_LOOKAHEAD_DAYS)


def ensure_periods(participation, version, *, today=None):
    """Create missing schedule windows through the current/future horizon.

    Finite habits have all their periods created once. Habits without an end
    date are extended to a short rolling horizon on reads and writes.
    """
    zone = ZoneInfo(version.timezone)
    today = today or local_today(version)
    through = _period_generation_end(version, today=today)

    latest = (
        participation.periods.filter(version=version)
        .order_by("-ends_at")
        .first()
    )
    if latest:
        from_date = latest.ends_at.astimezone(zone).date()
    else:
        from_date = version.start_date

    if from_date > through:
        return

    rows = []
    for window_start, window_end, _due_dates in scheduled_periods(
        from_date,
        through,
        version.period_type,
        version.schedule_rule,
    ):
        rows.append(
            HabitPeriod(
                participation=participation,
                version=version,
                starts_at=day_start(window_start, zone),
                ends_at=day_start(window_end + timedelta(days=1), zone),
            )
        )

    if rows:
        HabitPeriod.objects.bulk_create(rows, ignore_conflicts=True)


def save_plant(participation, plant):
    species, _ = PlantSpecies.objects.get_or_create(
        code=plant["species"],
        defaults={"name": PlantSpecies.Code(plant["species"]).label},
    )
    if not species.is_active:
        raise ValidationError({"plant": "این نوع گیاه فعال نیست."})

    nickname = plant.get("nickname", "") or ""
    UserPlant.objects.update_or_create(
        participation=participation,
        defaults={
            "owner_user": participation.user,
            "species": species,
            "nickname": nickname,
            "normalized_nickname": normalize_nickname(nickname),
        },
    )


def save_reminder(participation, reminder, timezone_name):
    reminder = reminder or {}
    values = {
    "enabled": reminder.get("enabled", False),
    "local_time": reminder.get("local_time"),
    "remind_before_minutes": reminder.get("remind_before_minutes", 120),
    "timezone": timezone_name,
    "message": reminder.get("message", ""),
    }
    # The UI has one reminder per habit. Remove any legacy duplicates first.
    existing = participation.reminders.order_by("id").first()
    participation.reminders.exclude(pk=getattr(existing, "pk", None)).delete()
    if existing:
        for field, value in values.items():
            setattr(existing, field, value)
        existing.save(update_fields=list(values.keys()))
    else:
        Reminder.objects.create(participation=participation, **values)


@transaction.atomic
def create_personal_challenge(*, user, data):
    data = dict(data)
    plant = data.pop("plant")
    reminder = data.pop("reminder", {})
    title = data.pop("title")
    description = data.pop("description", "")
    habit_kind = data.pop("habit_kind")

    challenge = Challenge.objects.create(
        created_by=user,
        visibility="personal",
        title=title,
        description=description,
        habit_kind=habit_kind,
    )
    version = ChallengeVersion.objects.create(challenge=challenge, **data)
    participation = Participation.objects.create(user=user, challenge=challenge)

    ensure_periods(participation, version)
    save_plant(participation, plant)
    save_reminder(participation, reminder, version.timezone)
    return challenge


def current_version(challenge):
    return challenge.versions.order_by("-version_no").first()


def period_dates(period):
    zone = ZoneInfo(period.version.timezone)
    start = period.starts_at.astimezone(zone).date()
    end = period.ends_at.astimezone(zone).date() - timedelta(days=1)
    return start, end


def period_outcome(period, today):
    """Return first/last due date, success flag, logs, and scheduled dates."""
    start, end = period_dates(period)
    version = period.version
    due_dates = due_dates_for_window(start, end, version.period_type, version.schedule_rule)
    logs = list(period.logs.all())
    logs_by_date = {log.local_date: log for log in logs}

    if not due_dates:
        return None, None, False, logs, due_dates

    all_dates_have_success = all(
        due_date in logs_by_date and successful(version, logs_by_date[due_date])
        for due_date in due_dates
    )
    is_complete_interval = today >= due_dates[-1]
    is_success = is_complete_interval and all_dates_have_success
    return due_dates[0], due_dates[-1], is_success, logs, due_dates


def metrics(challenge, *, now=None):
    participation = challenge.own_participations[0]
    version = challenge.current_versions[0]
    today = (now or timezone.now()).astimezone(ZoneInfo(version.timezone)).date()

    periods = list(participation.periods.all())
    rows = []
    successful_count = 0
    due_today = False
    done_today = False
    today_log = None

    for period in periods:
        first_due, last_due, is_success, logs, due_dates = period_outcome(period, today)
        if first_due is None:
            continue
        if is_success:
            successful_count += 1

        if first_due <= today:
            rows.append(
                (
                    first_due,
                    last_due,
                    is_success,
                    period.version.streak_policy,
                    period.version.period_type,
                )
            )

        if today in due_dates:
            due_today = True
            log = next((item for item in logs if item.local_date == today), None)
            if log:
                done_today = successful(period.version, log)
                today_log = {
                    "numeric_value": str(log.numeric_delta) if log.numeric_delta is not None else None,
                    "binary_value": log.binary_value,
                    "note": log.note,
                }

    current, best = streak(rows, today)

    if version.duration_days is None:
        # For an open-ended habit, 40 successful scheduled periods are the
        # plant-growth journey. The habit itself remains active after maturity.
        total_periods = OPEN_PROGRESS_TARGET_PERIODS
        completed_periods = min(successful_count, total_periods)
        progress = min(100, (200 * successful_count + total_periods) // (2 * total_periods))
        habit_status = "upcoming" if today < version.start_date else "active"
    else:
        total_periods = len(periods)
        completed_periods = successful_count
        if total_periods and successful_count == total_periods:
            progress = 100
            habit_status = "completed"
        else:
            progress = min(99, (200 * successful_count + total_periods) // (2 * total_periods)) if total_periods else 0
            end_date = challenge_end_date(version.start_date, version.duration_days)
            if today < version.start_date:
                habit_status = "upcoming"
                # A rescheduled group challenge can retain completed historical periods.
                if challenge.visibility != "group" or not successful_count:
                    progress = 0
            elif today > end_date:
                habit_status = "expired"
            else:
                habit_status = "active"

    return {
        "progress_percentage": progress,
        "completed_periods": completed_periods,
        "total_periods": total_periods,
        "current_streak": current,
        "best_streak": best,
        "streak_unit": {"daily": "day", "weekly": "week", "monthly": "month"}[version.period_type],
        "local_date": today,
        "due_today": due_today,
        "done_today": done_today,
        "today_log": today_log,
        "habit_status": habit_status,
    }


def set_log(challenge, day, data=None, *, participant_user=None):
    """PUT replaces today's log; DELETE removes it. Caller locks the Challenge."""
    version = current_version(challenge)
    today = local_today(version)
    if day != today:
        raise ValidationError({"date": "فعلاً فقط ثبت یا لغو عملکرد امروز مجاز است."})

    participation = challenge.participations.get(
    user=participant_user or challenge.created_by
    )

    if challenge.visibility == "group":
        from groups.services import ensure_member_periods
        ensure_member_periods(participation, version, today=today)
    else:
        ensure_periods(participation, version, today=today)

    zone = ZoneInfo(version.timezone)
    boundary = day_start(day, zone)
    period = (
        participation.periods.filter(starts_at__lte=boundary, ends_at__gt=boundary)
        .select_related("version")
        .first()
    )
    if not period:
        raise ValidationError({"date": "امروز طبق برنامه برای این عادت زمان انجام نیست."})

    start, end = period_dates(period)
    due_dates = due_dates_for_window(start, end, period.version.period_type, period.version.schedule_rule)
    if day not in due_dates:
        raise ValidationError({"date": "امروز جزو روزهای انتخاب‌شده این عادت نیست."})

    if data is None:
        period.logs.filter(local_date=day).delete()
    else:
        numeric_value = data.get("numeric_value")
        binary_value = data.get("binary_value")

        if period.version.goal_type == "binary":
            if numeric_value is not None:
                raise ValidationError({"numeric_value": "برای عادت دودویی مقدار عددی ارسال نکنید."})
            # One-click completion defaults to the success value. For a negative
            # habit this is False, meaning the unwanted behavior did not happen.
            if binary_value is None:
                binary_value = period.version.binary_success
            HabitLog.objects.update_or_create(
                period=period,
                local_date=day,
                defaults={
                    "numeric_delta": None,
                    "binary_value": binary_value,
                    "note": data.get("note", ""),
                },
            )
        else:
            if binary_value is not None:
                raise ValidationError({"binary_value": "برای عادت زمانی/تعدادی مقدار binary ارسال نکنید."})
            if numeric_value is None:
                # A one-click completion records the configured target value.
                numeric_value = period.version.target_value
            HabitLog.objects.update_or_create(
                period=period,
                local_date=day,
                defaults={
                    "numeric_delta": numeric_value,
                    "binary_value": None,
                    "note": data.get("note", ""),
                },
            )

    first_due, last_due, is_success, _logs, _dates = period_outcome(period, today)
    if is_success:
        period.result = "success"
        period.finalized_at = timezone.now()
    elif last_due is not None and last_due < today:
        period.result = "failure"
        period.finalized_at = timezone.now()
    else:
        period.result = "pending"
        period.finalized_at = None
    period.save(update_fields=["result", "finalized_at"])

    all_periods = list(
        participation.periods.select_related("version").prefetch_related("logs").all()
    )
    all_ok = bool(all_periods) and all(
        period_outcome(item, today)[2] for item in all_periods
    )
    if version.duration_days is not None and all_ok:
        participation.status = "completed"
        participation.completed_at = participation.completed_at or timezone.now()
    else:
        participation.status = "active"
        participation.completed_at = None
    participation.save(update_fields=["status", "completed_at"])


def edit_personal_challenge(challenge, data):
    """Edit personal habit; schedule/goal changes are locked after start/history."""
    data = dict(data)
    participation = challenge.participations.get(user=challenge.created_by)
    old_version = current_version(challenge)

    plant = data.pop("plant")
    reminder = data.pop("reminder", {})
    title = data.pop("title")
    description = data.pop("description")
    habit_kind = data.pop("habit_kind")

    version_fields = (
        "goal_type",
        "target_value",
        "unit",
        "comparison",
        "binary_success",
        "period_type",
        "schedule_rule",
        "start_date",
        "duration_days",
        "timezone",
        "streak_policy",
        "policy_config",
    )
    version_data = {key: data[key] for key in version_fields}
    version_changed = habit_kind != challenge.habit_kind or any(
        getattr(old_version, key) != value for key, value in version_data.items()
    )

    if version_changed:
        today = local_today(old_version)
        has_logs = participation.periods.filter(logs__isnull=False).exists()
        if today > old_version.start_date or has_logs:
            raise ValidationError({"detail": "تغییر هدف، نوع، برنامه یا قوانین بعد از شروع عادت/ثبت عملکرد فعلاً مجاز نیست."})
        if version_data["start_date"] < today:
            raise ValidationError({"start_date": "تاریخ شروع نباید در گذشته باشد."})

        participation.periods.all().delete()
        new_version = ChallengeVersion.objects.create(
            challenge=challenge,
            version_no=old_version.version_no + 1,
            **version_data,
        )
        ensure_periods(participation, new_version)

    challenge.title = title
    challenge.description = description
    challenge.habit_kind = habit_kind
    challenge.save(update_fields=["title", "description", "habit_kind"])

    save_plant(participation, plant)
    current = current_version(challenge)
    save_reminder(participation, reminder, current.timezone)


def toggle_garden_visibility(
    challenge,
    *,
    show_in_garden,
    participant_user=None,
):
    """Select/deselect a habit plant, enforcing five slots per user."""

    user = participant_user or challenge.created_by
    user_model = get_user_model()

    # Locking the user serializes concurrent slot
    # allocations for that owner.
    user_model.objects.select_for_update().get(pk=user.pk)

    participation = challenge.participations.get(user=user)
    plant = participation.plant

    if show_in_garden:
        selected_count = UserPlant.objects.filter(
            owner_user=user,
            show_in_garden=True,
        ).exclude(pk=plant.pk).count()

        if selected_count >= MAX_GARDEN_SLOTS:
            raise ValidationError({
                "show_in_garden": (
                    "باغچه حداکثر ۵ جایگاه دارد. "
                    "ابتدا یک گیاه را از باغچه خارج کنید."
                )
            })

        plant.show_in_garden = True
        plant.garden_selected_at = timezone.now()

    else:
        plant.show_in_garden = False
        plant.garden_selected_at = None

    plant.save(
        update_fields=[
            "show_in_garden",
            "garden_selected_at",
        ]
    )
