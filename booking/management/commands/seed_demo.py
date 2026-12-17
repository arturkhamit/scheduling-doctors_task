"""Create or refresh the demo accounts: doctors in several timezones with weekly schedules,
patients, and a few appointments so the lists are not empty. Safe to run again."""

import os
from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.utils import timezone

from booking.models import Appointment, User, WorkingHours
from booking.slots import free_slots
from booking.views import _patient_conflict

# Public demo logins, listed in the README on purpose; set DEMO_PASSWORD to use another one.
DEFAULT_PASSWORD = "demo-pass-2026"

MON_FRI, MON_THU, TUE_SAT, MON_WED_FRI = range(5), range(4), range(1, 6), (0, 2, 4)

# email, first name, last name, timezone, weekdays, shifts as (start, end, break_start, break_end)
DOCTORS = [
    ("olena.kovalenko@example.com", "Olena", "Kovalenko", "Europe/Kyiv", MON_FRI,
     [("09:00", "13:00", "11:00", "11:30"), ("15:00", "18:00", None, None)]),
    ("james.carter@example.com", "James", "Carter", "America/New_York", MON_THU,
     [("08:00", "16:00", "12:00", "13:00")]),
    ("aiko.tanaka@example.com", "Aiko", "Tanaka", "Asia/Tokyo", TUE_SAT,
     [("10:00", "14:00", None, None), ("17:00", "20:00", None, None)]),
    ("lucas.silva@example.com", "Lucas", "Silva", "Europe/Lisbon", MON_WED_FRI,
     [("07:30", "12:00", None, None)]),
]

# email, first name, last name, timezone, emails of the doctors they have upcoming appointments with
PATIENTS = [
    ("max.mueller@example.com", "Max", "Müller", "Europe/Berlin", ["olena.kovalenko@example.com", "james.carter@example.com"]),
    ("sofia.rossi@example.com", "Sofia", "Rossi", "America/Los_Angeles", ["olena.kovalenko@example.com", "aiko.tanaka@example.com"]),
    ("arjun.patel@example.com", "Arjun", "Patel", "Asia/Kolkata", ["james.carter@example.com", "lucas.silva@example.com"]),
]


def _time(value):
    return time.fromisoformat(value) if value else None


class Command(BaseCommand):
    help = "Create or refresh demo doctors, patients and appointments."

    def handle(self, *args, **options):
        password = os.environ.get("DEMO_PASSWORD") or DEFAULT_PASSWORD
        missing = 0
        with transaction.atomic():
            doctors = {}
            for email, first, last, tz, weekdays, shifts in DOCTORS:
                doctor = self._user(email, first, last, tz, User.Role.DOCTOR, password)
                doctor.working_hours.all().delete()
                WorkingHours.objects.bulk_create(
                    WorkingHours(doctor=doctor, weekday=day, start=_time(s), end=_time(e),
                                 break_start=_time(bs), break_end=_time(be))
                    for day in weekdays for s, e, bs, be in shifts
                )
                doctors[email] = doctor

            for n, (email, first, last, tz, booked_with) in enumerate(PATIENTS):
                patient = self._user(email, first, last, tz, User.Role.PATIENT, password)
                patient.appointments_as_patient.all().delete()
                missing += not self._past_appointment(patient, doctors[booked_with[0]], days_ago=3 + n)
                for k, doctor_email in enumerate(booked_with):
                    missing += not self._upcoming_appointment(patient, doctors[doctor_email], skip=2 * n + 3 * k)

        if missing:
            self.stderr.write(self.style.WARNING(f"{missing} demo appointment(s) could not be placed: no suitable free time."))
        self.stdout.write(self.style.SUCCESS(
            f"Demo data ready: {len(DOCTORS)} doctors, {len(PATIENTS)} patients, "
            f"{Appointment.objects.filter(patient__email__in=[p[0] for p in PATIENTS]).count()} appointments."
        ))

    @staticmethod
    def _user(email, first, last, tz, role, password):
        user = User.objects.filter(email=email).first()
        if user and (user.role != role or user.is_staff or user.is_superuser):
            # never take over an account that is not a demo account (the transaction undoes earlier steps)
            raise CommandError(f"{email} already belongs to a different account; refusing to change it.")
        user = user or User(email=email)
        user.first_name, user.last_name, user.timezone, user.role, user.is_active = first, last, tz, role, True
        user.set_password(password)
        user.save()
        return user

    @staticmethod
    def _upcoming_appointment(patient, doctor, skip):
        """Book a real free slot from tomorrow on, following the same rules as the booking page."""
        tomorrow = timezone.now() + timedelta(days=1)
        candidates = [s for s in free_slots(doctor) if s > tomorrow]
        for start in candidates[skip:] + candidates[:skip]:
            if _patient_conflict(patient, doctor, start) is None:
                try:
                    with transaction.atomic():
                        Appointment.objects.create(doctor=doctor, patient=patient, start=start)
                except IntegrityError:  # someone booked it a moment ago: try the next time
                    continue
                return True
        return False

    @staticmethod
    def _past_appointment(patient, doctor, days_ago):
        """A finished appointment at the start of the doctor's first shift on a recent working day."""
        tz = doctor.tzinfo
        today = timezone.now().astimezone(tz).date()
        for back in range(days_ago, days_ago + 7):
            day = today - timedelta(days=back)
            shift = doctor.working_hours.filter(weekday=day.weekday()).order_by("start").first()
            start = shift and datetime.combine(day, shift.start, tz)
            if start and not doctor.appointments_as_doctor.filter(start=start).exists():
                Appointment.objects.create(doctor=doctor, patient=patient, start=start)
                return True
        return False
