import json

from urllib.parse import parse_qs

from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.db import database_sync_to_async

from .chat_auth import consume_chat_ticket

from .chat_services import (
    is_active_member,
    create_group_message,
    allow_chat_event,
)


class GroupChatConsumer(AsyncJsonWebsocketConsumer):

    async def connect(self):
        self.joined_room = False

        self.group_id = self.scope[
            "url_route"
        ]["kwargs"]["group_id"]

        self.room_name = f"habitree.chat.{self.group_id}"

        query_params = parse_qs(
            self.scope["query_string"].decode()
        )

        ticket = query_params.get(
            "ticket", [None]
        )[0]

        self.user_id = await database_sync_to_async(
            consume_chat_ticket
        )(
            ticket,
            self.group_id,
        )

        if self.user_id is None:
            await self.close(code=4401)
            return

        if not await self.check_membership():
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(
            self.room_name,
            self.channel_name,
        )

        self.joined_room = True

        await self.accept()

        await self.send_json({
            "type": "chat.connected",
            "group_id": self.group_id,
        })

    async def disconnect(self, close_code):
        if getattr(self, "joined_room", False):
            await self.channel_layer.group_discard(
                self.room_name,
                self.channel_name,
            )

    async def check_membership(self):
        return await database_sync_to_async(
            is_active_member
        )(
            self.user_id,
            self.group_id,
        )

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if text_data is None or len(text_data) > 16000:
            await self.send_error("Invalid message payload.")
            return

        try:
            content = json.loads(text_data)
        except (ValueError, TypeError):
            await self.send_error("Invalid JSON.")
            return

        await self.receive_json(content)

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            await self.send_error("Invalid payload.")
            return

        if not await self.check_membership():
            await self.close(code=4403)
            return

        event_type = content.get("type")

        if event_type == "chat.message":
            allowed = await database_sync_to_async(
                allow_chat_event
            )(self.user_id, "message", 10)

            if not allowed:
                await self.send_error("Too many messages.")
                return

            await self.handle_message(content)

        elif event_type == "chat.typing":
            allowed = await database_sync_to_async(
                allow_chat_event
            )(self.user_id, "typing", 20)

            if allowed:
                await self.handle_typing(content)

        else:
            await self.send_error("Unknown event type.")

    async def handle_message(self, content):
        try:
            message = await database_sync_to_async(
                create_group_message
            )(
                self.user_id,
                self.group_id,
                content.get("content"),
            )

        except PermissionError:
            await self.close(code=4403)
            return

        except ValueError as exc:
            await self.send_error(str(exc))
            return

        await self.channel_layer.group_send(
            self.room_name,
            {
                "type": "broadcast_message",
                "message": message,
            },
        )

    async def broadcast_message(self, event):
        if not await self.check_membership():
            await self.close(code=4403)
            return

        await self.send_json({
            "type": "chat.message",
            **event["message"],
        })

    async def handle_typing(self, content):
        is_typing = content.get("is_typing")

        if not isinstance(is_typing, bool):
            await self.send_error("Invalid typing status.")
            return

        await self.channel_layer.group_send(
            self.room_name,
            {
                "type": "broadcast_typing",
                "user_id": self.user_id,
                "is_typing": is_typing,
            },
        )

    async def broadcast_typing(self, event):
        if not await self.check_membership():
            await self.close(code=4403)
            return

        if event["user_id"] == self.user_id:
            return

        await self.send_json({
            "type": "chat.typing",
            "user_id": event["user_id"],
            "is_typing": event["is_typing"],
        })

    async def send_error(self, message):
        await self.send_json({
            "type": "chat.error",
            "message": message,
        })