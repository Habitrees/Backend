from django.contrib import admin

from .models import Notification


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "kind",
        "title",
        "local_date",
        "created_at",
        "read_at",
    )
    list_filter = ("kind", "read_at", "created_at")
    search_fields = ("title", "body", "user__username", "user__phone")
    readonly_fields = (
        "user",
        "participation",
        "challenge",
        "reminder",
        "kind",
        "title",
        "body",
        "data",
        "dedupe_key",
        "local_date",
        "scheduled_for",
        "created_at",
        "read_at",
    )
