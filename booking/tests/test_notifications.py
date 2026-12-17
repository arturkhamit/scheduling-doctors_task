from django.core.cache import cache
import json
from datetime import time
from unittest import mock

from asgiref.sync import sync_to_async
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.db import SessionStore
from django.test import Client, TransactionTestCase
from django.urls import reverse

from booking.models import Appointment, User
from booking.routing import websocket_urlpatterns
from booking.slots import free_slots
from booking.tests.test_booking import PASSWORD, make_doctor


class NotificationTests(TransactionTestCase):
    """Notifications are sent after the commit, so these tests commit for real."""

    def setUp(self):
        cache.clear()  # connect-rate counters are keyed by user id, which repeats between tests
        self.doctor = make_doctor(shifts=[(d, time(9), time(12)) for d in range(7)], first_name="Greg", last_name="House")
        self.patient = User.objects.create_user("pat@x.com", PASSWORD, first_name="Max", last_name="Muller")
        self.slot = free_slots(self.doctor)[-1]
        self.patient_client, self.doctor_client = Client(), Client()
        self.patient_client.force_login(self.patient)
        self.doctor_client.force_login(self.doctor)

    async def listen(self, user, client=None):
        communicator = WebsocketCommunicator(URLRouter(websocket_urlpatterns), "/ws/notifications/")
        communicator.scope["user"] = user
        if client:
            communicator.scope["session"] = SessionStore(session_key=client.cookies["sessionid"].value)
        self.assertTrue((await communicator.connect())[0])
        return communicator

    async def book(self):
        return await sync_to_async(self.patient_client.post)(
            reverse("book", args=[self.doctor.pk]), {"start": int(self.slot.timestamp())}
        )

    async def test_doctor_hears_about_a_new_booking_in_own_timezone(self):
        doctor = await self.listen(self.doctor, self.doctor_client)
        await self.book()
        event = json.loads(await doctor.receive_from(timeout=5))
        self.assertEqual(event["type"], "notification")
        self.assertIn("New appointment: Max Muller", event["text"])
        self.assertIn(f"{self.slot:%H:%M}", event["text"])  # the doctor works in UTC
        await doctor.disconnect()

    async def test_cancellation_reaches_the_other_side_only(self):
        await self.book()
        appointment = await Appointment.objects.aget()
        doctor = await self.listen(self.doctor, self.doctor_client)
        patient = await self.listen(self.patient, self.patient_client)
        await sync_to_async(self.patient_client.post)(reverse("cancel_appointment", args=[appointment.pk]))
        self.assertIn("Max Muller cancelled", json.loads(await doctor.receive_from(timeout=5))["text"])
        self.assertTrue(await patient.receive_nothing())  # the one who cancelled gets no notification
        await doctor.disconnect()
        await patient.disconnect()

    async def test_doctor_cancelling_tells_the_patient(self):
        await self.book()
        appointment = await Appointment.objects.aget()
        patient = await self.listen(self.patient, self.patient_client)
        await sync_to_async(self.doctor_client.post)(reverse("cancel_appointment", args=[appointment.pk]))
        self.assertIn("Greg House cancelled", json.loads(await patient.receive_from(timeout=5))["text"])
        await patient.disconnect()

    async def test_other_users_hear_nothing(self):
        other = await sync_to_async(make_doctor)("doc2@x.com")
        other_client = Client()
        await sync_to_async(other_client.force_login)(other)
        stranger = await self.listen(other, other_client)
        await self.book()
        self.assertTrue(await stranger.receive_nothing())
        await stranger.disconnect()

    async def test_anonymous_is_closed_with_4403(self):
        communicator = WebsocketCommunicator(URLRouter(websocket_urlpatterns), "/ws/notifications/")
        communicator.scope["user"] = AnonymousUser()
        self.assertTrue((await communicator.connect())[0])
        self.assertEqual(await communicator.receive_output(), {"type": "websocket.close", "code": 4403})

    async def test_no_notification_after_logout(self):
        doctor = await self.listen(self.doctor, self.doctor_client)
        await sync_to_async(self.doctor_client.post)(reverse("logout"))  # deletes the session
        await self.book()
        self.assertEqual(await doctor.receive_output(), {"type": "websocket.close", "code": 4403})

    async def test_push_failure_does_not_break_the_booking(self):
        with mock.patch("channels.layers.InMemoryChannelLayer.group_send", side_effect=OSError("redis down")), \
                self.assertLogs("booking.notifications", "ERROR"):
            response = await self.book()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(await Appointment.objects.acount(), 1)

    async def test_rolled_back_booking_sends_nothing(self):
        doctor = await self.listen(self.doctor, self.doctor_client)
        other = await sync_to_async(User.objects.create_user)("other@x.com", PASSWORD)
        await Appointment.objects.acreate(doctor=self.doctor, patient=other, start=self.slot)
        # the page still thinks the slot is free, the insert then fails: a lost race
        with mock.patch("booking.views.free_slots", return_value=[self.slot]):
            await self.book()
        self.assertTrue(await doctor.receive_nothing())
        await doctor.disconnect()
