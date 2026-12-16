from django.conf import settings
from django.db import transaction
from django.core.cache import cache

from .models import GroupMember, GroupMessage
from .serializers import GroupMessageSerializer


def is_active_member(user_id, group_id):
    return GroupMember.objects.filter(
        user_id=user_id,
        group_id=group_id,
        status="active",
        user__is_active=True,
    ).exists()


@transaction.atomic
def create_group_message(user_id, group_id, content):
    member = (
        GroupMember.objects
        .select_for_update()
        .select_related("user")
        .filter(
            user_id=user_id,
            group_id=group_id,
            status="active",
            user__is_active=True,
        )
        .first()
    )

    if member is None:
        raise PermissionError("You are not an active group member.")

    if not isinstance(content, str):
        raise ValueError("Invalid message content.")

    content = content.strip()

    if not content:
        raise ValueError("Message cannot be empty.")

    if len(content) > settings.CHAT_MAX_MESSAGE_LENGTH:
        raise ValueError("Message is too long.")

    message = GroupMessage.objects.create(
        group_id=group_id,
        sender=member,
        content=content,
    )

    return dict(GroupMessageSerializer(message).data)


def allow_chat_event(user_id, event_type, limit):
    key = f"chat-rate:{user_id}:{event_type}"

    if cache.add(key, 1, timeout=10):
        return True

    try:
        return cache.incr(key) <= limit
    except ValueError:
        return False