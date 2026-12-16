from django.conf import settings

from rest_framework import generics
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import CursorPagination

from .models import GroupMessage
from .serializers import GroupMessageSerializer
from .chat_services import is_active_member
from .chat_auth import create_chat_ticket


class GroupMessagePagination(CursorPagination):
    page_size = 30
    ordering = ("-created_at", "-id")


class GroupMessageListView(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = GroupMessageSerializer
    pagination_class = GroupMessagePagination

    def get_queryset(self):
        group_id = self.kwargs["pk"]

        if not is_active_member(
            self.request.user.id,
            group_id,
        ):
            raise PermissionDenied(
                "You are not an active group member."
            )

        return (
            GroupMessage.objects
            .filter(group_id=group_id)
            .select_related("sender__user")
            .order_by("-created_at", "-id")
        )


class GroupChatTicketView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        if not is_active_member(
            request.user.id,
            pk,
        ):
            raise PermissionDenied(
                "You are not an active group member."
            )

        ticket = create_chat_ticket(
            user_id=request.user.id,
            group_id=pk,
        )

        response = Response({
            "ticket": ticket,
            "expires_in": settings.CHAT_TICKET_TTL,
        })

        response["Cache-Control"] = "no-store"

        return response