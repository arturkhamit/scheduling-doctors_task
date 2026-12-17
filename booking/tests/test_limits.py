from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from booking import otp
from booking.models import Appointment, User
from booking.ratelimit import too_many
from booking.views import MAX_UPCOMING, _patient_conflict

PASSWORD = "Sturdy-pass-123"


class LoginLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        User.objects.create_user("pat@x.com", PASSWORD)

    def login(self, password):
        return self.client.post(reverse("login"), {"username": "pat@x.com", "password": password})

    def test_password_guessing_is_stopped_even_with_the_right_password(self):
        for _ in range(10):
            self.login("wrong")
        self.assertRedirects(self.login(PASSWORD), reverse("login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_look_alike_spellings_share_one_limit(self):
        for _ in range(10):
            self.client.post(reverse("login"), {"username": "\uff50at@x.com", "password": "x"})  # fullwidth p
        self.assertRedirects(self.login(PASSWORD), reverse("login"))

    def test_guesses_from_elsewhere_do_not_lock_the_owner_out(self):
        for _ in range(10):
            self.client.post(reverse("login"), {"username": "pat@x.com", "password": "x"}, REMOTE_ADDR="6.6.6.6")
        self.assertRedirects(self.login(PASSWORD), reverse("home"))

    def test_successful_logins_are_not_counted(self):
        for _ in range(12):
            self.login(PASSWORD)
            self.client.logout()
        self.assertRedirects(self.login(PASSWORD), reverse("home"))

    def test_booking_posts_are_limited_per_user(self):
        self.client.force_login(User.objects.get(email="pat@x.com"))
        doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        for _ in range(10):
            self.client.post(reverse("book", args=[doctor.pk]), {"start": "0"})
        response = self.client.post(reverse("book", args=[doctor.pk]), {"start": "0"})
        self.assertRedirects(response, reverse("home"))

    def test_admin_login_goes_through_the_limited_one(self):
        response = self.client.get("/admin/login/?next=/admin/")
        self.assertRedirects(response, reverse("login") + "?next=/admin/", fetch_redirect_response=False)

    def test_signup_is_limited_per_ip(self):
        for _ in range(10):
            self.client.post(reverse("signup"), {"email": "bad"})
        self.assertRedirects(self.client.post(reverse("signup"), {"email": "bad"}), reverse("signup"))

    def test_cache_down_fails_open(self):
        with mock.patch("booking.ratelimit.cache.add", side_effect=ConnectionError), self.assertLogs("booking.ratelimit"):
            self.assertFalse(too_many("k", 1, 60))


class BookingLimitTests(TestCase):
    def test_upcoming_appointments_are_capped(self):
        patient = User.objects.create_user("pat@x.com", PASSWORD)
        soon = timezone.now() + timedelta(days=1)
        for i in range(MAX_UPCOMING):
            doctor = User.objects.create_user(f"doc{i}@x.com", PASSWORD, role=User.Role.DOCTOR)
            Appointment.objects.create(doctor=doctor, patient=patient, start=soon + timedelta(hours=i))
        other = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        self.assertIn("at most", _patient_conflict(patient, other, soon + timedelta(days=2)))

    def test_absurd_start_is_404_not_500(self):
        patient = User.objects.create_user("pat@x.com", PASSWORD, timezone="America/New_York")
        doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        self.client.force_login(patient)
        for start in ("-62135596800", "253402300799"):
            with self.subTest(start=start):
                response = self.client.post(reverse("book", args=[doctor.pk]), {"start": start})
                self.assertEqual(response.status_code, 404)


class StaffResetTests(TestCase):
    def test_staff_get_no_reset_email(self):
        from django.core import mail

        cache.clear()
        User.objects.create_user("admin@x.com", PASSWORD, is_staff=True)
        self.client.post(reverse("password_reset"), {"email": "admin@x.com"})
        self.assertEqual(len(mail.outbox), 0)


class StaffOTPTests(TestCase):
    def test_staff_cannot_sign_in_by_code(self):
        User.objects.create_user("admin@x.com", PASSWORD, is_staff=True)
        otp.send_code("admin@x.com")
        self.assertIsNone(otp.check_code("admin@x.com", "000000"))
        from django.core import mail

        self.assertEqual(len(mail.outbox), 0)
