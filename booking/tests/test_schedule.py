from datetime import time

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from booking.models import User, WorkingHours

PASSWORD = "Sturdy-pass-123"
FIELDS = ("start", "end", "break_start", "break_end", "shift2_start", "shift2_end", "shift2_break_start", "shift2_break_end")


def week(**days):
    """POST data for the schedule form.

    days maps "d<weekday>" to a tuple of up to 8 "HH:MM" strings in FIELDS order
    (first shift, its break, second shift, its break); listed days are marked as working.
    """
    data = {}
    for weekday in range(7):
        values = days.get(f"d{weekday}", ())
        for name, value in zip(FIELDS, list(values) + [""] * len(FIELDS)):
            data[f"day{weekday}-{name}"] = value
        if f"d{weekday}" in days:
            data[f"day{weekday}-works"] = "on"
    return data


def shifts(doctor):
    return [(s.weekday, s.start, s.end, s.break_start, s.break_end) for s in doctor.working_hours.all()]


class ScheduleTests(TestCase):
    def setUp(self):
        self.doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        self.client.force_login(self.doctor)
        self.url = reverse("schedule")

    def post(self, **days):
        return self.client.post(self.url, week(**days))

    def assertNothingSaved(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["has_errors"])
        self.assertFalse(WorkingHours.objects.exists())

    def test_doctor_saves_working_days(self):
        response = self.post(d0=("09:00", "17:00"), d2=("10:30", "14:00"))
        self.assertRedirects(response, self.url)
        self.assertEqual(shifts(self.doctor), [(0, time(9), time(17), None, None), (2, time(10, 30), time(14), None, None)])

    def test_shift_with_lunch_break(self):
        self.post(d0=("09:00", "17:00", "13:00", "14:00"))
        self.assertEqual(shifts(self.doctor), [(0, time(9), time(17), time(13), time(14))])

    def test_two_shifts_each_with_a_break(self):
        self.post(d1=("08:00", "12:00", "10:00", "10:30", "16:00", "20:00", "18:00", "18:30"))
        self.assertEqual(
            shifts(self.doctor),
            [(1, time(8), time(12), time(10), time(10, 30)), (1, time(16), time(20), time(18), time(18, 30))],
        )

    def test_second_shift_may_start_right_when_first_ends(self):
        self.post(d0=("09:00", "12:00", "", "", "12:00", "15:00"))
        self.assertEqual(len(shifts(self.doctor)), 2)

    def test_invalid_days_save_nothing(self):
        cases = {
            "end before start": ("17:00", "09:00"),
            "off the half-hour grid": ("09:15", "17:00"),
            "seconds are not allowed": ("09:00:30", "17:00"),
            "not a time": ("nine", "17:00"),
            "break without end": ("09:00", "17:00", "13:00", ""),
            "break outside the shift": ("09:00", "17:00", "17:00", "18:00"),
            "break touching shift start": ("09:00", "17:00", "09:00", "10:00"),
            "break ends before it starts": ("09:00", "17:00", "14:00", "13:00"),
            "second shift overlaps first": ("09:00", "13:00", "", "", "12:00", "15:00"),
            "second shift before first": ("14:00", "18:00", "", "", "08:00", "12:00"),
            "second shift without end": ("09:00", "12:00", "", "", "14:00", ""),
            "break in second shift outside it": ("09:00", "12:00", "", "", "14:00", "18:00", "19:00", "19:30"),
        }
        for name, day in cases.items():
            with self.subTest(name):
                self.assertNothingSaved(self.post(d0=day))

    def test_one_invalid_day_saves_nothing(self):
        self.assertNothingSaved(self.post(d0=("09:00", "17:00"), d1=("12:00", "11:00")))

    def test_saving_replaces_the_whole_schedule(self):
        self.post(d0=("09:00", "17:00"), d1=("09:00", "12:00", "", "", "14:00", "18:00"))
        self.post(d1=("08:00", "12:00"))
        self.assertEqual(shifts(self.doctor), [(1, time(8), time(12), None, None)])

    def test_day_off_without_times_is_accepted(self):
        data = week(d0=("09:00", "17:00"))
        del data["day1-start"], data["day1-end"]
        self.assertRedirects(self.client.post(self.url, data), self.url)
        self.assertEqual(len(shifts(self.doctor)), 1)

    def test_saved_shifts_are_shown_on_the_page(self):
        self.post(d3=("07:30", "11:00", "09:00", "09:30", "15:00", "19:00"))
        form = self.client.get(self.url).context["forms"][3]
        self.assertEqual(
            form.initial,
            {
                "works": True,
                "start": "07:30", "end": "11:00", "break_start": "09:00", "break_end": "09:30",
                "shift2_start": "15:00", "shift2_end": "19:00", "shift2_break_start": "", "shift2_break_end": "",
            },
        )

    def test_page_uses_half_hour_time_inputs(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'type="time"', count=7 * 8)
        self.assertContains(response, 'step="1800"', count=7 * 8)

    def test_doctor_only_changes_own_schedule(self):
        other = User.objects.create_user("other@x.com", PASSWORD, role=User.Role.DOCTOR)
        WorkingHours.objects.create(doctor=other, weekday=0, start=time(9), end=time(17))
        self.post()
        self.assertEqual(other.working_hours.count(), 1)

    def test_patient_is_forbidden(self):
        self.client.force_login(User.objects.create_user("pat@x.com", PASSWORD))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.post(d0=("09:00", "17:00")).status_code, 403)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), f"{reverse('login')}?next={self.url}")


class WorkingHoursModelTests(TestCase):
    def setUp(self):
        self.doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)

    def shift(self, start, end, break_start=None, break_end=None, doctor=None):
        return WorkingHours(
            doctor=doctor or self.doctor, weekday=0, start=start, end=end, break_start=break_start, break_end=break_end
        )

    def test_model_rejects_bad_shifts(self):
        patient = User.objects.create_user("pat@x.com", PASSWORD)
        for wh in (
            self.shift(time(9, 15), time(17)),
            self.shift(time(9), time(17), time(13, 10), time(14)),
            self.shift(time(9), time(17), doctor=patient),
            self.shift(time(17), time(9)),
            self.shift(time(9), time(17), time(13)),
            self.shift(time(9), time(17), time(8), time(10)),
        ):
            with self.subTest(str(wh)), self.assertRaises(ValidationError):
                wh.full_clean()

    def test_model_rejects_overlap_and_a_third_shift(self):
        self.shift(time(8), time(10)).save()
        self.shift(time(12), time(14)).save()
        with self.assertRaises(ValidationError):
            self.shift(time(9), time(11)).full_clean()
        with self.assertRaises(ValidationError):
            self.shift(time(16), time(18)).full_clean()

    def test_database_rejects_break_outside_shift(self):
        from django.db import IntegrityError

        with self.assertRaises(IntegrityError):
            self.shift(time(9), time(17), time(18), time(19)).save()


class WorkingHoursDatabaseTests(TestCase):
    def test_database_rejects_half_filled_break(self):
        from django.db import IntegrityError

        doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        with self.assertRaises(IntegrityError):
            WorkingHours.objects.create(doctor=doctor, weekday=0, start=time(9), end=time(17), break_start=time(12))

    def test_clean_with_missing_start_reports_error_not_crash(self):
        doctor = User.objects.create_user("doc@x.com", PASSWORD, role=User.Role.DOCTOR)
        wh = WorkingHours(doctor=doctor, weekday=0, start=None, end=time(17), break_start=time(12), break_end=time(13))
        with self.assertRaises(ValidationError):
            wh.full_clean()
