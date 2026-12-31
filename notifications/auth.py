import hashlib
import secrets

import redis
from django.conf import settings


def _redis():
    return redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)


def _ticket_key(ticket):
    digest = hashlib.sha256(ticket.encode("utf-8")).hexdigest()
    return f"notification-ws-ticket:{digest}"


def create_notification_ticket(user_id):
    ticket = secrets.token_urlsafe(32)
    _redis().set(
        _ticket_key(ticket),
        str(user_id),
        ex=settings.NOTIFICATION_WS_TICKET_TTL,
    )
    return ticket


def consume_notification_ticket(ticket):
    if not ticket or len(ticket) > 128:
        return None

    value = _redis().getdel(_ticket_key(ticket))
    if value is None:
        return None

    try:
        return int(value)
    except (TypeError, ValueError):
        return None
