import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from asgiref.sync import async_to_sync
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from channels.layers import get_channel_layer

from challenges.models import HabitLog, Reminder
from challenges.scheduling import challenge_end_date, scheduled_periods, successful

from .models import Notification

logger = logging.getLogger(__name__)


def _is_scheduled_on(version, day):
    if day < version.start_date:
        return False

    end_date = challenge_end_date(version.start_date, version.duration_days)
    if end_date is not None and day > end_date:
        return False

    return any(
        due_dates
        for _window_start, _window_end, due_dates in scheduled_periods(
            day,
            day,
            version.period_type,
            version.schedule_rule,
        )
        if day in due_dates
    )


def _already_completed_successfully(participation, day):
    logs = (
        HabitLog.objects.filter(
            period__participation=participation,
            local_date=day,
        )
        .select_related("period__version")
    )
    return any(successful(log.period.version, log) for log in logs)


def _dispatch_notification(notification):
    channel_layer = get_channel_layer()
    if channel_layer is None:
        return

    payload = {
        "id": notification.pk,
        "kind": notification.kind,
        "title": notification.title,
        "body": notification.body,
        "data": notification.data,
        "local_date": notification.local_date.isoformat(),
        "scheduled_for": notification.scheduled_for.isoformat(),
        "created_at": notification.created_at.isoformat(),
        "read_at": None,
    }

    try:
        async_to_sync(channel_layer.group_send)(
            f"notifications_user_{notification.user_id}",
            {
                "type": "notification_created",
                "notification": payload,
            },
        )
    except Exception:
        # The database record is durable; the client can fetch it after reconnect.
        logger.exception(
            "Could not push notification %s over WebSocket",
            notification.pk,
        )


def _create_notification(*, reminder, participation, version, day, send_at, due_at):
    challenge = participation.challenge
    custom_message = (reminder.message or "").strip()
    body = custom_message or (
        f"برای انجام عادت «{challenge.title}» آماده شو؛ "
        f"زمان برنامه‌ریزی‌شده {reminder.local_time.strftime('%H:%M')} است."
    )
    dedupe_key = f"habit-reminder:{reminder.pk}:{day.isoformat()}"

    try:
        with transaction.atomic():
            notification, created = Notification.objects.get_or_create(
                dedupe_key=dedupe_key,
                defaults={
                    "user": participation.user,
                    "participation": participation,
                    "challenge": challenge,
                    "reminder": reminder,
                    "kind": Notification.Kind.HABIT_REMINDER,
                    "title": "یادآوری عادت",
                    "body": body,
                    "data": {
                        "challenge_id": challenge.pk,
                        "participation_id": participation.pk,
                        "reminder_id": reminder.pk,
                        "period_type": version.period_type,
                        "local_date": day.isoformat(),
                        "local_time": reminder.local_time.strftime("%H:%M"),
                    },
                    "local_date": day,
                    "scheduled_for": send_at,
                },
            )
            if created:
                transaction.on_commit(
                    lambda notification_id=notification.pk: _dispatch_by_id(
                        notification_id
                    )
                )
            return created
    except IntegrityError:
        # Concurrent workers may race on the unique dedupe key.
        return False


def _dispatch_by_id(notification_id):
    try:
        notification = Notification.objects.get(pk=notification_id)
    except Notification.DoesNotExist:
        return
    _dispatch_notification(notification)


def process_due_reminders(*, now=None, limit=1000):
    """
    Create notifications for reminders whose lead time has arrived.

    A reminder is sent only on a scheduled date, after its lead-time instant
    and before the habit's due time. For a zero-minute lead, a short grace
    window accommodates the worker's polling interval.
    """
    now = now or timezone.now()
    created_count = 0
    processed = 0

    reminders = (
        Reminder.objects.filter(
            enabled=True,
            participation__status="active",
            participation__challenge__status="active",
            participation__user__is_active=True,
        )
        .select_related(
            "participation__user",
            "participation__challenge",
        )
        .order_by("pk")[:limit]
    )

    for reminder in reminders:
        processed += 1
        participation = reminder.participation
        challenge = participation.challenge

        if not reminder.local_time:
            continue

        version = challenge.versions.order_by("-version_no").first()
        if version is None:
            continue

        timezone_name = reminder.timezone or version.timezone
        try:
            zone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning(
                "Skipping reminder %s: invalid timezone %r",
                reminder.pk,
                timezone_name,
            )
            continue

        local_now = now.astimezone(zone)
        today = local_now.date()

        # Do not notify a group member for dates before joining.
        joined_date = participation.joined_at.astimezone(zone).date()
        effective_date = version.effective_from.astimezone(zone).date()
        if today < max(joined_date, effective_date):
            continue

        if not _is_scheduled_on(version, today):
            continue

        if _already_completed_successfully(participation, today):
            continue

        due_at = datetime.combine(today, reminder.local_time, tzinfo=zone)
        send_at = due_at - timedelta(
            minutes=reminder.remind_before_minutes
        )

        if reminder.remind_before_minutes == 0:
            grace_end = due_at + timedelta(
                seconds=max(60, settings.REMINDER_WORKER_INTERVAL_SECONDS * 2)
            )
            is_due_now = send_at <= local_now < grace_end
        else:
            is_due_now = send_at <= local_now < due_at

        if not is_due_now:
            continue

        if _create_notification(
            reminder=reminder,
            participation=participation,
            version=version,
            day=today,
            send_at=send_at,
            due_at=due_at,
        ):
            created_count += 1

    return {
        "processed": processed,
        "created": created_count,
    }
