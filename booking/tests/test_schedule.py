from datetime import time

from django.test import TestCase
from django.urls import reverse

from booking.models import User, WorkingHours

PASSWORD = "Sturdy-pass-123"


def week(**days):
    """POST data for the schedule form; days maps weekday number to (start, end)."""
    data = {}
    for weekday in range(7):
        start, end = days.get(f"d{weekday}", ("09:00", "17:00"))
        data[f"day{weekday}-start"] = start
        data[f"day{weekday}-end"] = end
        if f"d{weekday}" in days:
            data[f"day{weekday}-works"] = "on"
    return data


class ScheduleTests(TestCase):
    def setUp(self):
        self.doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        self.client.force_login(self.doctor)
        self.url = reverse("schedule")

    def test_doctor_saves_working_days(self):
        response = self.client.post(self.url, week(d0=("09:00", "17:00"), d2=("10:30", "14:00")))
        self.assertRedirects(response, self.url)
        hours = {(wh.weekday, wh.start, wh.end) for wh in self.doctor.working_hours.all()}
        self.assertEqual(hours, {(0, time(9), time(17)), (2, time(10, 30), time(14))})

    def test_unchecking_a_day_removes_it_and_updates_others(self):
        self.client.post(self.url, week(d0=("09:00", "17:00"), d1=("09:00", "17:00")))
        self.client.post(self.url, week(d1=("08:00", "12:00")))
        self.assertEqual(
            [(wh.weekday, wh.start, wh.end) for wh in self.doctor.working_hours.all()],
            [(1, time(8), time(12))],
        )

    def test_end_must_be_after_start(self):
        response = self.client.post(self.url, week(d0=("17:00", "09:00")))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(WorkingHours.objects.exists())

    def test_times_off_the_half_hour_grid_are_rejected(self):
        self.client.post(self.url, week(d0=("09:15", "17:00")))
        self.assertFalse(WorkingHours.objects.exists())

    def test_one_invalid_day_saves_nothing(self):
        self.client.post(self.url, week(d0=("09:00", "17:00"), d1=("12:00", "11:00")))
        self.assertFalse(WorkingHours.objects.exists())

    def test_saved_hours_are_shown_on_the_page(self):
        self.client.post(self.url, week(d3=("07:30", "11:00")))
        form = self.client.get(self.url).context["forms"][3]
        self.assertEqual(form.initial, {"works": True, "start": "07:30", "end": "11:00"})

    def test_doctor_only_changes_own_schedule(self):
        other = User.objects.create_user("other@x.com", PASSWORD, role=User.Role.DOCTOR)
        WorkingHours.objects.create(doctor=other, weekday=0, start=time(9), end=time(17))
        self.client.post(self.url, week())
        self.assertEqual(other.working_hours.count(), 1)

    def test_patient_is_forbidden(self):
        self.client.force_login(User.objects.create_user("pat@x.com", PASSWORD))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, week(d0=("09:00", "17:00"))).status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), f"{reverse('login')}?next={self.url}")


class WorkingHoursModelTests(TestCase):
    def test_model_rejects_off_grid_times_and_non_doctors(self):
        from django.core.exceptions import ValidationError

        doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        patient = User.objects.create_user("pat@x.com", PASSWORD)
        for wh in (
            WorkingHours(doctor=doctor, weekday=0, start=time(9, 15), end=time(17)),
            WorkingHours(doctor=patient, weekday=0, start=time(9), end=time(17)),
            WorkingHours(doctor=doctor, weekday=0, start=time(17), end=time(9)),
        ):
            with self.assertRaises(ValidationError):
                wh.full_clean()


class NonWorkingDayTests(TestCase):
    def test_day_off_without_times_is_accepted(self):
        doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        self.client.force_login(doctor)
        data = week(d0=("09:00", "17:00"))
        del data["day1-start"], data["day1-end"]
        self.assertRedirects(self.client.post(reverse("schedule"), data), reverse("schedule"))
        self.assertEqual(doctor.working_hours.count(), 1)
