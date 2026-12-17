import json
from importlib import import_module
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY
from django.utils.crypto import constant_time_compare
from django.utils import timezone

from . import chat, notifications
from .models import Message, User
from .ratelimit import too_many

CLOSE_NOT_ALLOWED = 4403  # not a participant, or the chat is closed: the client must not reconnect
CLOSE_TOO_MANY = 4429  # connecting too often; the client retries later with backoff
MAX_CONNECTS_PER_MINUTE = 30  # per user, chat and notification sockets together


def connecting_too_often(user):
    return user.is_authenticated and too_many(f"rl:ws:user:{user.pk}", MAX_CONNECTS_PER_MINUTE, 60)
MAX_FRAME_CHARS = 16 * 1024  # a 2000-character message in JSON is far below this


def still_logged_in(scope, user):
    """The socket's user was read once at connect: check the session and the account again,
    the way Django checks every HTTP request (logout, deactivation, password change)."""
    key = scope["session"].session_key
    fresh = import_module(settings.SESSION_ENGINE).SessionStore(session_key=key)  # logout deletes it
    current = User.objects.filter(pk=user.pk, is_active=True).first()
    return (
        current is not None
        and fresh.get(SESSION_KEY) == str(user.pk)
        # a password change (e.g. a reset) invalidates the sessions made with the old password
        and constant_time_compare(fresh.get(HASH_SESSION_KEY, ""), current.get_session_auth_hash())
    )


class ChatConsumer(AsyncWebsocketConsumer):
    """ws/appointments/<pk>/chat/?after=<last message id>: live messages of one appointment's chat."""

    group = None

    async def connect(self):
        self.user = self.scope["user"]
        self.appointment_id = self.scope["url_route"]["kwargs"]["pk"]
        too_often = await database_sync_to_async(connecting_too_often)(self.user)
        appointment = None if too_often else await database_sync_to_async(chat.appointment_for)(self.user, self.appointment_id)
        allowed = appointment is not None and appointment.chat_open
        if allowed:  # join before accepting: nothing sent after "connected" can be missed
            self.group = chat.group_name(self.appointment_id)
            await self.channel_layer.group_add(self.group, self.channel_name)
        # accept, then close with our own code: a refused handshake reaches the browser only as 1006
        await self.accept()
        if not allowed:
            await self.close(code=CLOSE_TOO_MANY if too_often else CLOSE_NOT_ALLOWED)
            return
        # messages sent while this window was disconnected; reading them here marks them read once
        missed = await database_sync_to_async(self._missed)(appointment, self._after())
        for data in missed:
            await self.send(text_data=json.dumps({"type": "message", **data}))
        if missed:  # a reconnect with nothing new costs no write
            await database_sync_to_async(chat.mark_read)(appointment, self.user)

    async def disconnect(self, code):
        if self.group:
            await self.channel_layer.group_discard(self.group, self.channel_name)

    async def receive(self, text_data=None, bytes_data=None):
        try:  # parsing first: junk frames cost no database queries
            if len(text_data or "") > MAX_FRAME_CHARS:
                raise ValueError("frame too large")
            text = json.loads(text_data or "")["text"]
        except (ValueError, KeyError, TypeError):
            await self.send(text_data=json.dumps({"type": "error", "message": "Invalid message."}))
            return
        # the user was read once at connect: a logout or a deactivation since then ends the chat
        if not await database_sync_to_async(self._still_logged_in)():
            await self.close(code=CLOSE_NOT_ALLOWED)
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
        if not await database_sync_to_async(self._still_logged_in)():  # same gate as for sending
            await self.close(code=CLOSE_NOT_ALLOWED)
            return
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
        return [chat.payload(m) for m in chat.latest(appointment, after)]

    def _mark_read(self, message_id):
        # the message came through this chat's group, which only its participants can join
        Message.objects.filter(pk=message_id, read_at__isnull=True).update(read_at=timezone.now())


class NotificationConsumer(AsyncWebsocketConsumer):
    """ws/notifications/: live notifications for the logged-in user. Server to client only."""

    group = None

    async def connect(self):
        self.user = self.scope["user"]
        too_often = await database_sync_to_async(connecting_too_often)(self.user)
        allowed = self.user.is_authenticated and not too_often
        if allowed:  # join before accepting: nothing sent after "connected" can be missed
            self.group = notifications.user_group(self.user.id)
            await self.channel_layer.group_add(self.group, self.channel_name)
        await self.accept()
        if not allowed:
            await self.close(code=CLOSE_TOO_MANY if too_often else CLOSE_NOT_ALLOWED)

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
