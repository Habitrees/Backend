from rest_framework import serializers

from .models import Notification


class NotificationReadSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = (
            "id",
            "kind",
            "title",
            "body",
            "data",
            "local_date",
            "scheduled_for",
            "created_at",
            "read_at",
        )
        read_only_fields = fields


class NotificationTicketResponseSerializer(serializers.Serializer):
    ticket = serializers.CharField()
    expires_in = serializers.IntegerField()
    websocket_path = serializers.CharField()
