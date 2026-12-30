from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.contrib.auth import get_user_model

from .auth import consume_notification_ticket


@database_sync_to_async
def _active_user_exists(user_id):
    return get_user_model().objects.filter(
        pk=user_id,
        is_active=True,
    ).exists()


class NotificationConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        query_string = self.scope.get("query_string", b"").decode("utf-8")
        ticket = parse_qs(query_string).get("ticket", [None])[0]

        try:
            user_id = await database_sync_to_async(
                consume_notification_ticket
            )(ticket)
        except Exception:
            user_id = None

        if not user_id or not await _active_user_exists(user_id):
            await self.close(code=4401)
            return

        self.user_id = user_id
        self.group_name = f"notifications_user_{user_id}"

        await self.channel_layer.group_add(
            self.group_name,
            self.channel_name,
        )
        await self.accept()

    async def disconnect(self, close_code):
        group_name = getattr(self, "group_name", None)
        if group_name:
            await self.channel_layer.group_discard(
                group_name,
                self.channel_name,
            )

    async def notification_created(self, event):
        await self.send_json({
            "type": "notification.created",
            "notification": event["notification"],
        })
