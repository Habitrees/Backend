from django.conf import settings
from django.db import models


class Notification(models.Model):
    class Kind(models.TextChoices):
        HABIT_REMINDER = "habit_reminder", "Habit reminder"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    participation = models.ForeignKey(
        "challenges.Participation",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notifications",
    )
    challenge = models.ForeignKey(
        "challenges.Challenge",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notifications",
    )
    reminder = models.ForeignKey(
        "challenges.Reminder",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notifications",
    )

    kind = models.CharField(
        max_length=32,
        choices=Kind.choices,
        default=Kind.HABIT_REMINDER,
    )
    title = models.CharField(max_length=160)
    body = models.TextField()
    data = models.JSONField(default=dict, blank=True)

    # One reminder per participation and local calendar date.
    dedupe_key = models.CharField(max_length=180, unique=True)
    local_date = models.DateField()
    scheduled_for = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "user_notifications"
        ordering = ("-created_at", "-pk")
        indexes = [
            models.Index(
                fields=["user", "read_at", "-created_at"],
                name="notif_user_read_created_idx",
            ),
            models.Index(
                fields=["user", "-created_at"],
                name="notif_user_created_idx",
            ),
        ]

    def __str__(self):
        return f"{self.user_id}: {self.title}"
