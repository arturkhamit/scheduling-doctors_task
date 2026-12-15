from django.test import TestCase, override_settings
from django.urls import reverse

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
        self.assertEqual(user.username, "ann@example.com")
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


class LoginTests(TestCase):
    def setUp(self):
        User.objects.create_user(username="ann@example.com", email="ann@example.com", password=PASSWORD)

    def test_login_with_email_in_any_case(self):
        response = self.client.post(reverse("login"), {"username": "ANN@example.com", "password": PASSWORD})
        self.assertRedirects(response, reverse("home"))

    def test_wrong_password_fails(self):
        response = self.client.post(reverse("login"), {"username": "ann@example.com", "password": "nope"})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)


class ProfileTests(TestCase):
    def test_profile_requires_login(self):
        response = self.client.get(reverse("profile"))
        self.assertRedirects(response, f"{reverse('login')}?next={reverse('profile')}")

    def test_user_changes_timezone(self):
        user = User.objects.create_user(username="ann@example.com", password=PASSWORD)
        self.client.force_login(user)
        self.client.post(reverse("profile"), {"first_name": "Ann", "last_name": "Lee", "timezone": "Asia/Tokyo"})
        user.refresh_from_db()
        self.assertEqual(user.timezone, "Asia/Tokyo")
