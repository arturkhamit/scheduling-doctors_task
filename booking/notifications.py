"""Live notifications pushed through the channel layer (Redis) to whoever is online.

Nothing is stored: a user who is offline when it happens never gets the notification.
That is a product decision: the appointment lists stay the source of truth.
"""

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.db import transaction

logger = logging.getLogger(__name__)


def user_group(user_id):
    return f"user-{user_id}"


def _push(user_id, text):
    try:
        async_to_sync(get_channel_layer().group_send)(user_group(user_id), {"type": "notify", "text": text})
    except Exception:  # a lost notification must never break the booking itself
        logger.exception("Notification push failed", extra={"user_id": user_id})


def _when(user, start):
    return f"{start.astimezone(user.tzinfo):%a %d %b, %H:%M}"  # in the recipient's own timezone


def booked(appointment):
    """Tell the doctor about a new appointment, once the booking is committed."""
    doctor, patient, start = appointment.doctor, appointment.patient, appointment.start
    transaction.on_commit(lambda: _push(doctor.id, f"New appointment: {patient} on {_when(doctor, start)}."))


def cancelled(appointment, by):
    """Tell the other side that `by` cancelled the appointment."""
    other = appointment.patient if by == appointment.doctor else appointment.doctor
    start = appointment.start
    transaction.on_commit(lambda: _push(other.id, f"{by} cancelled the appointment on {_when(other, start)}."))
