from django.db import IntegrityError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from booking.models import User

PASSWORD = "Sturdy-pass-123"


def signup_data(**overrides):
    data = {
        "email": "Ann@Example.com",
        "first_name": "Ann",
        "last_name": "Lee",
        "role": "patient",
        "timezone": "Europe/Kyiv",
        "password1": PASSWORD,
        "password2": PASSWORD,
        "invite_code": "",
    }
    data.update(overrides)
    return data


@override_settings(DOCTOR_INVITE_CODE="secret-code")
class SignUpTests(TestCase):
    def signup(self, **overrides):
        return self.client.post(reverse("signup"), signup_data(**overrides))

    def test_patient_signs_up_without_code_and_is_logged_in(self):
        response = self.signup()
        self.assertRedirects(response, reverse("home"))
        user = User.objects.get()
        self.assertEqual(user.email, "ann@example.com")
        self.assertEqual(user.role, User.Role.PATIENT)
        self.assertEqual(user.timezone, "Europe/Kyiv")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_doctor_without_code_is_rejected(self):
        response = self.signup(role="doctor")
        self.assertEqual(response.status_code, 200)
        self.assertIn("invite_code", response.context["form"].errors)
        self.assertFalse(User.objects.exists())

    def test_doctor_with_wrong_code_is_rejected(self):
        self.signup(role="doctor", invite_code="guess")
        self.assertFalse(User.objects.exists())

    def test_doctor_with_right_code_signs_up(self):
        self.signup(role="doctor", invite_code="secret-code")
        self.assertTrue(User.objects.get().is_doctor)

    def test_patient_with_invite_code_stays_patient(self):
        self.signup(invite_code="secret-code")
        self.assertFalse(User.objects.get().is_doctor)

    @override_settings(DOCTOR_INVITE_CODE="")
    def test_doctor_signup_closed_when_no_code_configured(self):
        self.signup(role="doctor", invite_code="")
        self.assertFalse(User.objects.exists())

    def test_duplicate_email_in_other_case_is_rejected(self):
        self.signup()
        self.client.logout()
        self.signup(email="ANN@example.COM")
        self.assertEqual(User.objects.count(), 1)

    def test_unknown_timezone_is_rejected(self):
        self.signup(timezone="Mars/Olympus")
        self.assertFalse(User.objects.exists())

    def test_signed_in_user_is_sent_home_from_signup_and_login(self):
        self.signup()
        self.assertRedirects(self.client.get(reverse("signup")), reverse("home"))
        self.assertRedirects(self.client.get(reverse("login")), reverse("home"))


class UserModelTests(TestCase):
    def test_email_is_unique_regardless_of_case_at_db_level(self):
        User.objects.create_user("ann@example.com", PASSWORD)
        with self.assertRaises(IntegrityError):
            User.objects.create_user("ANN@example.com", PASSWORD)


class LoginTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ann@example.com", PASSWORD)

    def login(self, email="ann@example.com", password=PASSWORD, url=None):
        return self.client.post(url or reverse("login"), {"username": email, "password": password})

    def test_login_with_email_in_any_case(self):
        self.assertRedirects(self.login(email="ANN@example.com"), reverse("home"))

    def test_wrong_password_fails(self):
        self.assertEqual(self.login(password="nope").status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_user_cannot_log_in(self):
        self.user.is_active = False
        self.user.save()
        self.login()
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_next_is_followed_only_for_local_paths(self):
        login_url = reverse("login")
        self.assertRedirects(self.login(url=f"{login_url}?next=/profile/"), "/profile/")
        self.client.logout()
        for evil in ("https://evil.com", "//evil.com"):
            response = self.login(url=f"{login_url}?next={evil}")
            self.assertEqual(response["Location"], reverse("home"))
            self.client.logout()

    def test_logout_requires_post(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("logout")).status_code, 405)
        self.client.post(reverse("logout"))
        self.assertNotIn("_auth_user_id", self.client.session)


class ProfileTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("ann@example.com", PASSWORD)

    def test_profile_requires_login(self):
        response = self.client.get(reverse("profile"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('profile')}")

    def test_user_changes_timezone_but_not_role_or_email(self):
        self.client.force_login(self.user)
        self.client.post(
            reverse("profile"),
            {"first_name": "Ann", "last_name": "Lee", "timezone": "Asia/Tokyo", "role": "doctor", "email": "x@y.z"},
        )
        self.user.refresh_from_db()
        self.assertEqual(self.user.timezone, "Asia/Tokyo")
        self.assertEqual(self.user.role, User.Role.PATIENT)
        self.assertEqual(self.user.email, "ann@example.com")


class TimezoneMiddlewareTests(TestCase):
    def current_tz_after_request(self):
        self.client.get(reverse("home"))
        return timezone.get_current_timezone_name()

    def test_user_timezone_is_activated(self):
        self.client.force_login(User.objects.create_user("a@x.com", PASSWORD, timezone="Asia/Tokyo"))
        self.assertEqual(self.current_tz_after_request(), "Asia/Tokyo")

    def test_bad_stored_timezone_falls_back_to_utc(self):
        user = User.objects.create_user("a@x.com", PASSWORD)
        User.objects.filter(pk=user.pk).update(timezone="Bad/Zone")  # bypasses validation
        self.client.force_login(user)
        self.assertEqual(self.current_tz_after_request(), "UTC")
