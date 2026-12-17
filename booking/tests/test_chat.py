from django.core.cache import cache
import json
from datetime import timedelta
from unittest import mock

from asgiref.sync import sync_to_async
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from django.contrib.sessions.backends.db import SessionStore
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from booking import chat
from booking.models import Appointment, Message, User
from booking.routing import websocket_urlpatterns

PASSWORD = "Sturdy-pass-123"


def make_appointment(days=1):
    doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR, first_name="Greg", last_name="House")
    patient = User.objects.create_user("pat@x.com", PASSWORD, first_name="Max", last_name="Muller")
    start = (timezone.now() + timedelta(days=days)).replace(second=0, microsecond=0)
    return Appointment.objects.create(doctor=doctor, patient=patient, start=start)


class ChatPageTests(TestCase):
    def setUp(self):
        self.appointment = make_appointment()
        self.doctor, self.patient = self.appointment.doctor, self.appointment.patient
        self.url = reverse("appointment_chat", args=[self.appointment.pk])
        self.client.force_login(self.patient)

    def send(self, text):
        return self.client.post(self.url, {"text": text})

    def test_both_sides_can_write_and_read(self):
        self.assertRedirects(self.send("Hello doctor"), self.url)
        self.client.force_login(self.doctor)
        self.send("Hello Max")
        response = self.client.get(self.url)
        self.assertContains(response, "Hello doctor")
        self.assertContains(response, "Hello Max")
        self.assertEqual([m.sender for m in self.appointment.messages.all()], [self.patient, self.doctor])

    def test_strangers_and_anonymous_cannot_open_or_write(self):
        for user in (User.objects.create_user("x@x.com", PASSWORD), User.objects.create_user("d2@x.com", PASSWORD, role=User.Role.DOCTOR)):
            with self.subTest(user=user):
                self.client.force_login(user)
                self.assertEqual(self.client.get(self.url).status_code, 404)
                self.assertEqual(self.send("hi").status_code, 404)
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), f"{reverse('login')}?next={self.url}")
        self.assertFalse(Message.objects.exists())

    def test_text_is_escaped(self):
        self.send("<script>alert(1)</script>")
        response = self.client.get(self.url)
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;")

    def test_empty_and_too_long_messages_are_rejected(self):
        for text in ("", "   ", "x" * (Message.MAX_LENGTH + 1)):
            with self.subTest(length=len(text)):
                self.send(text)
        self.assertFalse(Message.objects.exists())

    def test_chat_closes_a_week_after_the_appointment(self):
        Appointment.objects.filter(pk=self.appointment.pk).update(start=timezone.now() - timedelta(days=8))
        self.send("Too late?")
        self.assertFalse(Message.objects.exists())
        self.assertContains(self.client.get(self.url), "This chat is closed")

    def test_sending_too_fast_is_limited(self):
        for i in range(chat.MAX_PER_MINUTE + 2):
            self.send(f"message {i}")
        self.assertEqual(Message.objects.count(), chat.MAX_PER_MINUTE)

    def test_unread_count_on_home_and_reading_clears_it(self):
        self.send("Question about my appointment")
        self.client.force_login(self.doctor)
        self.assertContains(self.client.get(reverse("home")), "Chat (1 new)")
        self.client.get(self.url)
        self.assertNotContains(self.client.get(reverse("home")), "1 new")
        self.client.force_login(self.patient)  # own messages never count as unread
        self.assertNotContains(self.client.get(reverse("home")), "new)")

    def test_cancelling_the_appointment_removes_its_chat(self):
        self.send("See you")
        self.client.post(reverse("cancel_appointment", args=[self.appointment.pk]))
        self.assertFalse(Message.objects.exists())


class ChatSocketTests(TransactionTestCase):
    """The consumer runs its database work in other threads, so these tests commit for real."""

    def setUp(self):
        cache.clear()  # connect-rate counters are keyed by user id, which repeats between tests
        self.appointment = make_appointment()
        self.doctor, self.patient = self.appointment.doctor, self.appointment.patient

    @staticmethod
    def _session_for(user):
        client = Client()
        client.force_login(user)
        return SessionStore(session_key=client.cookies["sessionid"].value)

    async def open(self, user, after=0):
        communicator = WebsocketCommunicator(
            URLRouter(websocket_urlpatterns), f"/ws/appointments/{self.appointment.pk}/chat/?after={after}"
        )
        communicator.scope["user"] = user
        communicator.scope["session"] = await sync_to_async(self._session_for)(user)
        connected, _ = await communicator.connect()
        self.assertTrue(connected)
        return communicator

    async def test_message_reaches_the_other_side_and_is_saved(self):
        patient, doctor = await self.open(self.patient), await self.open(self.doctor)
        await patient.send_to(text_data=json.dumps({"text": "Hi doctor"}))
        for side in (patient, doctor):
            event = json.loads(await side.receive_from())
            self.assertEqual((event["type"], event["text"], event["sender_id"]), ("message", "Hi doctor", self.patient.id))
        saved = await Message.objects.aget()
        self.assertEqual((saved.text, saved.sender_id), ("Hi doctor", self.patient.id))
        self.assertIsNotNone(saved.read_at)  # the doctor's window was open
        await patient.disconnect()
        await doctor.disconnect()

    async def test_strangers_are_closed_with_4403(self):
        stranger = await User.objects.acreate(email="x@x.com")
        communicator = await self.open(stranger)
        self.assertEqual(await communicator.receive_output(), {"type": "websocket.close", "code": 4403})

    async def test_closed_chat_is_closed_with_4403(self):
        await Appointment.objects.filter(pk=self.appointment.pk).aupdate(start=timezone.now() - timedelta(days=8))
        communicator = await self.open(self.patient)
        self.assertEqual(await communicator.receive_output(), {"type": "websocket.close", "code": 4403})

    async def test_missed_messages_are_sent_on_reconnect(self):
        first = await Message.objects.acreate(appointment=self.appointment, sender=self.doctor, text="one")
        await Message.objects.acreate(appointment=self.appointment, sender=self.doctor, text="two")
        communicator = await self.open(self.patient, after=first.id)
        self.assertEqual(json.loads(await communicator.receive_from())["text"], "two")
        self.assertTrue(await communicator.receive_nothing())
        await communicator.disconnect()

    async def test_bad_input_gets_an_error_not_a_crash(self):
        communicator = await self.open(self.patient)
        for raw in ("{not json", "[1, 2]", json.dumps({"text": 5}), json.dumps({"text": ""}), "x" * 20000):
            with self.subTest(raw=raw):
                await communicator.send_to(text_data=raw)
                self.assertEqual(json.loads(await communicator.receive_from())["type"], "error")
        self.assertEqual(await Message.objects.acount(), 0)
        await communicator.disconnect()

    async def test_logout_deactivation_or_password_change_ends_an_open_chat(self):
        for end in ("logout", "deactivate", "password"):
            with self.subTest(end=end):
                communicator = await self.open(self.patient)
                if end == "logout":
                    await communicator.scope["session"].adelete()
                elif end == "deactivate":
                    await User.objects.filter(pk=self.patient.pk).aupdate(is_active=False)
                else:
                    user = await User.objects.aget(pk=self.patient.pk)
                    user.set_password("A-new-password-456")
                    await user.asave()
                await communicator.send_to(text_data=json.dumps({"text": "still here?"}))
                self.assertEqual(await communicator.receive_output(), {"type": "websocket.close", "code": 4403})
                await User.objects.filter(pk=self.patient.pk).aupdate(is_active=True)
        self.assertEqual(await Message.objects.acount(), 0)

    async def test_incoming_messages_stop_after_logout(self):
        patient, doctor = await self.open(self.patient), await self.open(self.doctor)
        await doctor.scope["session"].adelete()  # the doctor logged out in another tab
        await patient.send_to(text_data=json.dumps({"text": "private"}))
        await patient.receive_from()  # the sender's own copy
        self.assertEqual(await doctor.receive_output(), {"type": "websocket.close", "code": 4403})
        await patient.disconnect()

    async def test_too_many_connects_are_closed_with_4429(self):
        from booking.consumers import MAX_CONNECTS_PER_MINUTE

        for _ in range(MAX_CONNECTS_PER_MINUTE):
            await (await self.open(self.patient)).disconnect()
        communicator = await self.open(self.patient)
        self.assertEqual(await communicator.receive_output(), {"type": "websocket.close", "code": 4429})

    async def test_garbage_after_is_treated_as_zero(self):
        await Message.objects.acreate(appointment=self.appointment, sender=self.doctor, text="hello")
        communicator = WebsocketCommunicator(URLRouter(websocket_urlpatterns), f"/ws/appointments/{self.appointment.pk}/chat/?after=abc")
        communicator.scope["user"] = self.patient
        communicator.scope["session"] = await sync_to_async(self._session_for)(self.patient)
        self.assertTrue((await communicator.connect())[0])
        self.assertEqual(json.loads(await communicator.receive_from())["text"], "hello")
        await communicator.disconnect()

    async def test_redis_outage_on_send_does_not_lose_the_message(self):
        communicator = await self.open(self.patient)
        with mock.patch("channels.layers.InMemoryChannelLayer.group_send", side_effect=OSError("redis down")), \
                self.assertLogs("booking.chat", "ERROR"):
            await communicator.send_to(text_data=json.dumps({"text": "saved anyway"}))
            event = json.loads(await communicator.receive_from())
        self.assertEqual((event["type"], event["text"]), ("message", "saved anyway"))
        self.assertEqual(await Message.objects.acount(), 1)
        await communicator.disconnect()

