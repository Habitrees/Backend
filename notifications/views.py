from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema, OpenApiParameter
from rest_framework import serializers
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .auth import create_notification_ticket
from .models import Notification
from .serializers import (
    NotificationReadSerializer,
    NotificationTicketResponseSerializer,
)


TAG = ["Notifications"]


class NotificationListView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAG,
        parameters=[
            OpenApiParameter("limit", int, required=False),
            OpenApiParameter("offset", int, required=False),
            OpenApiParameter("unread_only", bool, required=False),
        ],
    )
    def get(self, request):
        try:
            limit = int(request.query_params.get("limit", 20))
            offset = int(request.query_params.get("offset", 0))
        except (TypeError, ValueError):
            raise serializers.ValidationError(
                {"detail": "limit و offset باید عدد باشند."}
            )

        if not 1 <= limit <= 100 or not 0 <= offset <= 100000:
            raise serializers.ValidationError(
                {"detail": "limit باید بین ۱ تا ۱۰۰ و offset نامنفی باشد."}
            )

        unread_only = request.query_params.get("unread_only", "false").lower()
        if unread_only not in ("true", "false", "1", "0"):
            raise serializers.ValidationError(
                {"unread_only": "مقدار باید true یا false باشد."}
            )

        base_qs = Notification.objects.filter(user=request.user)
        unread_count = base_qs.filter(read_at__isnull=True).count()
        qs = base_qs
        if unread_only in ("true", "1"):
            qs = qs.filter(read_at__isnull=True)

        total = qs.count()
        rows = qs[offset:offset + limit]

        return Response({
            "count": total,
            "unread_count": unread_count,
            "next_offset": offset + limit if offset + limit < total else None,
            "results": NotificationReadSerializer(rows, many=True).data,
        })


class NotificationUnreadCountView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG)
    def get(self, request):
        count = Notification.objects.filter(
            user=request.user,
            read_at__isnull=True,
        ).count()
        return Response({"unread_count": count})


class NotificationReadView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=None, responses=NotificationReadSerializer)
    def post(self, request, pk):
        notification = get_object_or_404(
            Notification,
            pk=pk,
            user=request.user,
        )
        if notification.read_at is None:
            notification.read_at = timezone.now()
            notification.save(update_fields=["read_at"])
        return Response(NotificationReadSerializer(notification).data)


class NotificationReadAllView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(tags=TAG, request=None)
    def post(self, request):
        updated = Notification.objects.filter(
            user=request.user,
            read_at__isnull=True,
        ).update(read_at=timezone.now())
        return Response({"updated": updated})


class NotificationWebSocketTicketView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=TAG,
        request=None,
        responses=NotificationTicketResponseSerializer,
    )
    def post(self, request):
        ticket = create_notification_ticket(request.user.pk)
        return Response({
            "ticket": ticket,
            "expires_in": 60,
            "websocket_path": "/ws/notifications/",
        })
