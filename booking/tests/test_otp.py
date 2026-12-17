import re
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from booking import otp
from booking.models import LoginCode, User

PASSWORD = "Sturdy-pass-123"


def code_from(message):
    return re.search(r"\b(\d{6})\b", message.body).group(1)


class OTPTests(TestCase):
    def setUp(self):
        cache.clear()  # rate limit counters
        self.user = User.objects.create_user("pat@x.com", PASSWORD)

    def ask(self, email="pat@x.com"):
        return self.client.post(reverse("otp_request"), {"email": email})

    def enter(self, code):
        return self.client.post(reverse("otp_verify"), {"code": code})

    def logged_in(self):
        return self.client.session.get("_auth_user_id") == str(self.user.pk)

    def test_right_code_logs_in_once(self):
        self.assertRedirects(self.ask("PAT@x.com"), reverse("otp_verify"))
        code = code_from(mail.outbox[0])
        self.assertEqual(mail.outbox[0].to, ["pat@x.com"])
        self.assertNotIn(code, LoginCode.objects.get().code_hash)  # only a keyed hash is stored
        self.assertRedirects(self.enter(code), reverse("home"))
        self.assertTrue(self.logged_in())
        self.assertIsNone(otp.check_code("pat@x.com", code))  # used: never works again

    def test_wrong_and_expired_codes_fail(self):
        self.ask()
        code = code_from(mail.outbox[0])
        wrong = f"{(int(code) + 1) % 10**6:06d}"
        self.assertEqual(self.enter(wrong).status_code, 200)
        self.assertFalse(self.logged_in())
        LoginCode.objects.update(created_at=LoginCode.objects.get().created_at - timedelta(minutes=11))
        self.enter(code)
        self.assertFalse(self.logged_in())

    def test_five_wrong_tries_burn_the_code(self):
        self.ask()
        code = code_from(mail.outbox[0])
        wrong = f"{(int(code) + 1) % 10**6:06d}"
        for _ in range(LoginCode.MAX_ATTEMPTS):
            self.enter(wrong)
        self.enter(code)
        self.assertFalse(self.logged_in())

    def test_a_new_code_cancels_the_old_one(self):
        self.ask()
        old = code_from(mail.outbox[0])
        self.ask()
        new = code_from(mail.outbox[1])
        if old != new:
            self.enter(old)
            self.assertFalse(self.logged_in())
        self.enter(new)
        self.assertTrue(self.logged_in())

    def test_unknown_or_inactive_email_looks_the_same_and_sends_nothing(self):
        User.objects.create_user("gone@x.com", PASSWORD, is_active=False)
        known = self.ask()
        for email in ("nobody@x.com", "gone@x.com"):
            with self.subTest(email=email):
                response = self.ask(email)
                self.assertRedirects(response, reverse("otp_verify"))
        self.assertEqual(len(mail.outbox), 1)  # only the real, active account got an email
        self.assertEqual(known.status_code, 302)

    def test_sending_is_rate_limited(self):
        for _ in range(5):
            self.ask()
        self.assertEqual(len(mail.outbox), 3)
        self.assertContains(self.ask(), "Too many attempts")

    def test_bad_input_is_rejected_without_crashing(self):
        self.ask()
        for code in ("", "12345", "1234567", "abcdef", " 12 34 "):
            with self.subTest(code=code):
                self.assertEqual(self.enter(code).status_code, 200)
        self.assertFalse(self.logged_in())

    def test_verify_without_asking_first_goes_back(self):
        self.assertRedirects(self.client.get(reverse("otp_verify")), reverse("otp_request"))

    def test_mail_failure_is_logged_and_looks_like_success(self):
        with mock.patch("booking.otp.send_mail", side_effect=OSError("smtp down")), self.assertLogs("booking.views", "ERROR"):
            response = self.ask()
        self.assertRedirects(response, reverse("otp_verify"))  # same as for an unknown email


class ClientIPTests(TestCase):
    def ip(self, remote, forwarded=None):
        from django.test import RequestFactory
        from booking.ratelimit import client_ip

        meta = {"REMOTE_ADDR": remote}
        if forwarded is not None:
            meta["HTTP_X_FORWARDED_FOR"] = forwarded
        return client_ip(RequestFactory().get("/", **meta))

    def test_header_is_ignored_without_a_trusted_proxy(self):
        self.assertEqual(self.ip("1.2.3.4", "9.9.9.9"), "1.2.3.4")

    def test_behind_the_proxy_the_appended_hop_counts_not_a_forged_one(self):
        with self.settings(TRUSTED_PROXIES=frozenset({"10.0.0.2"})):
            self.assertEqual(self.ip("10.0.0.2", "6.6.6.6, 1.2.3.4"), "1.2.3.4")  # 6.6.6.6 was forged by the client
            self.assertEqual(self.ip("10.0.0.2"), "10.0.0.2")


class PasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("pat@x.com", PASSWORD)

    def ask(self, email="pat@x.com"):
        return self.client.post(reverse("password_reset"), {"email": email})

    def test_link_sets_a_new_password_once(self):
        self.assertRedirects(self.ask("Pat@X.com"), reverse("password_reset_done"))
        link = re.search(r"https?://\S+", mail.outbox[0].body).group(0)
        path = link.split("testserver", 1)[1]
        form_page = self.client.get(path, follow=True)  # Django swaps the token for a session first
        self.assertTrue(form_page.context["validlink"])
        new = "A-new-password-456"
        self.client.post(form_page.redirect_chain[-1][0], {"new_password1": new, "new_password2": new})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(new))
        self.assertFalse(self.client.get(path, follow=True).context["validlink"])  # used: no longer valid

    def test_new_password_cancels_open_sign_in_codes(self):
        self.client.post(reverse("otp_request"), {"email": "pat@x.com"})
        self.ask()
        link = re.search(r"https?://\S+", mail.outbox[-1].body).group(0)
        page = self.client.get(link.split("testserver", 1)[1], follow=True)
        new = "A-new-password-456"
        self.client.post(page.redirect_chain[-1][0], {"new_password1": new, "new_password2": new})
        self.assertFalse(LoginCode.objects.filter(used_at__isnull=True).exists())

    def test_mail_failure_looks_like_success(self):
        with mock.patch("django.contrib.auth.forms.PasswordResetForm.send_mail", side_effect=OSError("smtp down")), \
                self.assertLogs("booking.views", "ERROR"):
            self.assertRedirects(self.ask(), reverse("password_reset_done"))

    def test_unknown_email_looks_the_same_and_sends_nothing(self):
        self.assertRedirects(self.ask("nobody@x.com"), reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def test_requests_are_rate_limited(self):
        for _ in range(5):
            self.ask()
        self.assertEqual(len(mail.outbox), 3)

    def test_login_page_links_to_both(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, reverse("otp_request"))
        self.assertContains(response, reverse("password_reset"))
