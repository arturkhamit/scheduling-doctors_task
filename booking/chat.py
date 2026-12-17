"""Doctor-patient chat of one appointment: the rules shared by the chat page and the WebSocket.

The database is the source of truth: a message is saved first and only then pushed to whoever
is connected, so a lost WebSocket or channel layer never loses a message.
"""

import logging
from datetime import timedelta

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Appointment, Message

MAX_PER_MINUTE = 10  # per sender, across all chats

logger = logging.getLogger(__name__)


class ChatError(Exception):
    """A message that may not be sent; the text is shown to the user."""


def group_name(appointment_id):
    return f"chat-{appointment_id}"


def appointment_for(user, appointment_id):
    """The appointment if the user is its patient or its doctor, else None."""
    if not user.is_authenticated:
        return None
    return (
        Appointment.objects.select_related("doctor", "patient")
        .filter(Q(patient=user) | Q(doctor=user), pk=appointment_id)
        .first()
    )


def payload(message):
    return {
        "id": message.id,
        "sender_id": message.sender_id,
        "sender": str(message.sender),
        "text": message.text,
        "created_at": message.created_at.isoformat(),
    }


def post_message(user, appointment_id, text):
    """Check every rule again and save the message. Returns its payload or raises ChatError."""
    if not isinstance(text, str) or not text.strip():
        raise ChatError("Write a message first.")
    text = text.strip()
    if len(text) > Message.MAX_LENGTH:
        raise ChatError(f"A message can be at most {Message.MAX_LENGTH} characters.")
    with transaction.atomic():
        appointment = appointment_for(user, appointment_id)
        if appointment is None:
            raise ChatError("This chat is not available.")
        if not appointment.chat_open:
            raise ChatError("This chat is closed.")
        minute_ago = timezone.now() - timedelta(minutes=1)
        if Message.objects.filter(sender=user, created_at__gte=minute_ago).count() >= MAX_PER_MINUTE:
            raise ChatError("You are sending messages too fast. Please wait a minute.")
        message = Message.objects.create(appointment=appointment, sender=user, text=text)
    return payload(message)


def broadcast(appointment_id, data):
    """Push a saved message to every open chat window of the appointment (from sync code).
    A failure is only logged: the message is already saved and windows fetch it on reconnect."""
    try:
        async_to_sync(get_channel_layer().group_send)(group_name(appointment_id), {"type": "chat.message", "message": data})
    except Exception:
        logger.exception("Chat broadcast failed", extra={"appointment_id": appointment_id})


def mark_read(appointment, reader):
    """Mark the other side's messages as read by `reader`."""
    appointment.messages.filter(read_at__isnull=True).exclude(sender=reader).update(read_at=timezone.now())


HISTORY = 200  # messages shown when a chat opens or reconnects


def latest(appointment, after=0):
    """The newest HISTORY messages after id `after`, oldest first."""
    newest = appointment.messages.filter(id__gt=after).select_related("sender").order_by("-created_at", "-id")
    return list(newest[:HISTORY])[::-1]
