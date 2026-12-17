import json
from importlib import import_module
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.utils import timezone

from . import chat, notifications
from .models import Message, User

CLOSE_NOT_ALLOWED = 4403  # not a participant, or the chat is closed: the client must not reconnect
MAX_FRAME_CHARS = 16 * 1024  # a 2000-character message in JSON is far below this


def still_logged_in(scope, user):
    """The socket's user was read once at connect: check the session and the account again."""
    key = scope["session"].session_key
    fresh = import_module(settings.SESSION_ENGINE).SessionStore(session_key=key)  # logout deletes it
    return fresh.get(SESSION_KEY) == str(user.pk) and User.objects.filter(pk=user.pk, is_active=True).exists()


class ChatConsumer(AsyncWebsocketConsumer):
    """ws/appointments/<pk>/chat/?after=<last message id>: live messages of one appointment's chat."""

    group = None

    async def connect(self):
        self.user = self.scope["user"]
        self.appointment_id = self.scope["url_route"]["kwargs"]["pk"]
        appointment = await database_sync_to_async(chat.appointment_for)(self.user, self.appointment_id)
        # accept, then close with our own code: a refused handshake reaches the browser only as 1006
        await self.accept()
        if appointment is None or not appointment.chat_open:
            await self.close(code=CLOSE_NOT_ALLOWED)
            return
        self.group = chat.group_name(self.appointment_id)
        await self.channel_layer.group_add(self.group, self.channel_name)
        # messages sent while this window was disconnected; reading them here marks them read once
        for data in await database_sync_to_async(self._missed)(appointment, self._after()):
            await self.send(text_data=json.dumps({"type": "message", **data}))
        await database_sync_to_async(chat.mark_read)(appointment, self.user)

    async def disconnect(self, code):
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        # the user was read once at connect: a logout or a deactivation since then ends the chat
        if not await database_sync_to_async(self._still_logged_in)():
            await self.close(code=CLOSE_NOT_ALLOWED)
            return
        try:
            if len(text_data or "") > MAX_FRAME_CHARS:
                raise ValueError("frame too large")
            text = json.loads(text_data or "")["text"]
        except (ValueError, KeyError, TypeError):
            await self.send(text_data=json.dumps({"type": "error", "message": "Invalid message."}))
            return
        try:
            data = await database_sync_to_async(chat.post_message)(self.user, self.appointment_id, text)
        except chat.ChatError as exc:
            await self.send(text_data=json.dumps({"type": "error", "message": str(exc)}))
            return
        try:
            await self.channel_layer.group_send(self.group, {"type": "chat.message", "message": data})
        except Exception:  # saved already: the other side gets it on its next reconnect
            chat.logger.exception("Chat broadcast failed", extra={"appointment_id": self.appointment_id})
            await self.send(text_data=json.dumps({"type": "message", **data}))

    async def chat_message(self, event):
        data = event["message"]
        await self.send(text_data=json.dumps({"type": "message", **data}))
        if data["sender_id"] != self.user.id:  # the window is open, so the reader sees it now
            await database_sync_to_async(self._mark_read)(data["id"])

    def _still_logged_in(self):
        return still_logged_in(self.scope, self.user)

    def _after(self):
        raw = parse_qs(self.scope.get("query_string", b"").decode()).get("after", ["0"])[0]
        return int(raw) if raw.isdigit() else 0

    @staticmethod
    def _missed(appointment, after):
        return [chat.payload(m) for m in appointment.messages.filter(id__gt=after).select_related("sender")]

    def _mark_read(self, message_id):
        # the message came through this chat's group, which only its participants can join
        Message.objects.filter(pk=message_id, read_at__isnull=True).update(read_at=timezone.now())


class NotificationConsumer(AsyncWebsocketConsumer):
    """ws/notifications/: live notifications for the logged-in user. Server to client only."""

    group = None

    async def connect(self):
        self.user = self.scope["user"]
        await self.accept()
        if not self.user.is_authenticated:
            await self.close(code=CLOSE_NOT_ALLOWED)
            return
        self.group = notifications.user_group(self.user.id)
        await self.channel_layer.group_add(self.group, self.channel_name)

    async def disconnect(self, code):
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        pass  # nothing to send this way

    async def notify(self, event):
        # names and times are personal data: never deliver them to a socket whose user logged out
        if not await database_sync_to_async(still_logged_in)(self.scope, self.user):
            await self.close(code=CLOSE_NOT_ALLOWED)
            return
        await self.send(text_data=json.dumps({"type": "notification", "text": event["text"]}))
