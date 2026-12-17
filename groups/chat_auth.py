import secrets
import hashlib
import redis

from django.conf import settings


def get_redis_client():
    return redis.Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
    )


def ticket_key(ticket):
    digest = hashlib.sha256(
        ticket.encode("utf-8")
    ).hexdigest()

    return f"chat-ticket:{digest}"


def create_chat_ticket(user_id, group_id):
    ticket = secrets.token_urlsafe(32)

    client = get_redis_client()

    client.set(
        ticket_key(ticket),
        f"{user_id}:{group_id}",
        ex=settings.CHAT_TICKET_TTL,
    )

    return ticket


def consume_chat_ticket(ticket, group_id):
    if not ticket or len(ticket) > 128:
        return None

    client = get_redis_client()

    value = client.getdel(ticket_key(ticket))

    if value is None:
        return None

    user_id, ticket_group_id = value.split(":", 1)

    if int(ticket_group_id) != group_id:
        return None

    return int(user_id)