from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from booking.management.commands.seed_demo import DEFAULT_PASSWORD, DOCTORS, PATIENTS
from booking.models import Appointment, User


@mock.patch.dict("os.environ", {"DEMO_PASSWORD": ""})  # tests use the default password
def seed():
    call_command("seed_demo", stdout=StringIO(), stderr=StringIO())


class SeedDemoTests(TestCase):
    def test_creates_doctors_with_schedules_and_patients_with_appointments(self):
        seed()
        doctors = User.objects.filter(role=User.Role.DOCTOR)
        self.assertEqual(doctors.count(), len(DOCTORS))
        self.assertEqual(len({d.timezone for d in doctors}), len(DOCTORS))  # all in different timezones
        for doctor in doctors:
            self.assertTrue(doctor.working_hours.exists(), doctor)
        now = timezone.now()
        for email, *_ in PATIENTS:
            patient = User.objects.get(email=email, role=User.Role.PATIENT)
            mine = patient.appointments_as_patient
            self.assertEqual(mine.filter(start__gt=now).count(), 2, email)
            self.assertEqual(mine.filter(start__lt=now).count(), 1, email)

    def test_running_twice_does_not_duplicate(self):
        seed()
        counts = (User.objects.count(), Appointment.objects.count())
        seed()
        self.assertEqual((User.objects.count(), Appointment.objects.count()), counts)

    def test_keeps_bookings_made_by_other_patients(self):
        seed()
        reviewer = User.objects.create_user("reviewer@x.com", "Sturdy-pass-123")
        doctor = User.objects.get(email=DOCTORS[0][0])
        Appointment.objects.create(doctor=doctor, patient=reviewer, start=timezone.now().replace(microsecond=0) + timedelta(days=20))
        seed()
        self.assertEqual(reviewer.appointments_as_patient.count(), 1)

    def test_demo_logins_work(self):
        seed()
        for email in (DOCTORS[0][0], PATIENTS[0][0]):
            with self.subTest(email=email):
                self.client.post(reverse("login"), {"username": email, "password": DEFAULT_PASSWORD})
                self.assertIn("_auth_user_id", self.client.session)
                self.client.logout()

    def test_upcoming_demo_appointments_follow_the_booking_rules(self):
        seed()
        for a in Appointment.objects.filter(start__gt=timezone.now()):
            others = Appointment.objects.filter(patient=a.patient).exclude(pk=a.pk)
            self.assertFalse(others.filter(start__gt=a.start - a.DURATION, start__lt=a.start + a.DURATION).exists())
            local = a.start.astimezone(a.doctor.tzinfo)
            t = local.time()
            self.assertTrue(
                any(
                    s.start <= t < s.end and not (s.break_start and s.break_start <= t < s.break_end)
                    for s in a.doctor.working_hours.filter(weekday=local.weekday())
                ),
                f"{a} is outside working hours or in a break",
            )

    def test_refuses_to_take_over_a_non_demo_account(self):
        # someone registered a demo doctor's email as a patient, with their own bookings
        email = DOCTORS[0][0]
        User.objects.create_user(email, "Sturdy-pass-123", first_name="Real", last_name="Person")
        with self.assertRaises(CommandError):
            seed()
        user = User.objects.get(email=email)
        self.assertEqual((user.role, user.first_name), (User.Role.PATIENT, "Real"))
        self.assertTrue(user.check_password("Sturdy-pass-123"))
        self.assertEqual(User.objects.count(), 1)  # nothing else was created either
