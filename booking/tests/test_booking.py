from datetime import UTC, datetime, time, timedelta
from unittest import mock
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from booking.models import Appointment, User, WorkingHours
from booking.slots import free_slots

PASSWORD = "Sturdy-pass-123"


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def make_doctor(email="doc@x.com", tz="UTC", shifts=(), **extra):
    doctor = User.objects.create_user(email, PASSWORD, role=User.Role.DOCTOR, timezone=tz, **extra)
    for weekday, start, end, *brk in shifts:
        WorkingHours.objects.create(
            doctor=doctor, weekday=weekday, start=start, end=end,
            break_start=brk[0] if brk else None, break_end=brk[1] if brk else None,
        )
    return doctor


# Monday 2027-01-04 08:00 UTC, before anyone's working day starts.
MONDAY_MORNING = utc(2027, 1, 4, 6, 0)


class FreeSlotsTests(TestCase):
    def test_shift_is_cut_into_half_hours_without_the_break(self):
        doctor = make_doctor(shifts=[(0, time(9), time(12), time(10), time(11))])
        slots = free_slots(doctor, now=MONDAY_MORNING, days=1)
        self.assertEqual(slots, [utc(2027, 1, 4, 9, 0), utc(2027, 1, 4, 9, 30), utc(2027, 1, 4, 11, 0), utc(2027, 1, 4, 11, 30)])

    def test_two_shifts_on_one_day(self):
        doctor = make_doctor(shifts=[(0, time(8), time(9)), (0, time(16), time(17))])
        slots = free_slots(doctor, now=MONDAY_MORNING, days=1)
        self.assertEqual([s.hour for s in slots], [8, 8, 16, 16])

    def test_past_and_taken_slots_are_hidden(self):
        doctor = make_doctor(shifts=[(0, time(9), time(11))])
        patient = User.objects.create_user("pat@x.com", PASSWORD)
        Appointment.objects.create(doctor=doctor, patient=patient, start=utc(2027, 1, 4, 10, 0))
        slots = free_slots(doctor, now=utc(2027, 1, 4, 9, 10), days=1)
        self.assertEqual(slots, [utc(2027, 1, 4, 9, 30), utc(2027, 1, 4, 10, 30)])

    def test_horizon_limits_how_far_ahead(self):
        doctor = make_doctor(shifts=[(d, time(9), time(10)) for d in range(7)])
        slots = free_slots(doctor, now=MONDAY_MORNING, days=14)
        self.assertEqual(len(slots), 28)
        self.assertLess(slots[-1], utc(2027, 1, 18))

    def test_hours_are_in_the_doctors_timezone(self):
        # Kyiv is UTC+2 in winter: 09:00 there is 07:00 UTC.
        doctor = make_doctor(tz="Europe/Kyiv", shifts=[(0, time(9), time(10))])
        slots = free_slots(doctor, now=utc(2027, 1, 3, 12, 0), days=2)
        self.assertEqual(slots, [utc(2027, 1, 4, 7, 0), utc(2027, 1, 4, 7, 30)])

    def test_spring_forward_skips_missing_local_times(self):
        # New York, Sunday 2027-03-14: clocks jump from 02:00 to 03:00.
        doctor = make_doctor(tz="America/New_York", shifts=[(6, time(1), time(4))])
        slots = free_slots(doctor, now=utc(2027, 3, 13, 12, 0), days=2)
        local = [s.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M") for s in slots]
        self.assertEqual(local, ["01:00", "01:30", "03:00", "03:30"])

    def test_fall_back_gives_each_local_time_once(self):
        # New York, Sunday 2027-11-07: 01:00-02:00 happens twice; slots use the first one.
        doctor = make_doctor(tz="America/New_York", shifts=[(6, time(0), time(3))])
        slots = free_slots(doctor, now=utc(2027, 11, 6, 12, 0), days=2)
        local = [s.astimezone(ZoneInfo("America/New_York")).strftime("%H:%M") for s in slots]
        self.assertEqual(local, ["00:00", "00:30", "01:00", "01:30", "02:00", "02:30"])
        self.assertEqual(len(set(slots)), len(slots))


class BookingBase(TestCase):
    def setUp(self):
        # A doctor working every day 09:00-12:00 UTC; tests book tomorrow.
        self.doctor = make_doctor(shifts=[(d, time(9), time(12)) for d in range(7)], first_name="Greg", last_name="House")
        self.patient = User.objects.create_user("pat@x.com", PASSWORD, timezone="Europe/Berlin")
        self.client.force_login(self.patient)
        self.slot = free_slots(self.doctor)[-1]
        self.berlin = ZoneInfo("Europe/Berlin")
        self.day_url = f"{reverse('doctor_detail', args=[self.doctor.pk])}?date={self.slot.astimezone(self.berlin).date()}"

    def book(self, start=None, doctor=None):
        start = start or self.slot
        return self.client.post(reverse("book", args=[(doctor or self.doctor).pk]), {"start": int(start.timestamp())})


class BookingTests(BookingBase):
    def test_patient_books_a_free_slot(self):
        response = self.book()
        self.assertRedirects(response, reverse("home"))
        appointment = Appointment.objects.get()
        self.assertEqual((appointment.doctor, appointment.patient, appointment.start), (self.doctor, self.patient, self.slot))
        self.assertNotIn(self.slot, free_slots(self.doctor))

    def test_confirmation_page_shows_time_in_patient_timezone(self):
        response = self.client.get(reverse("book", args=[self.doctor.pk]), {"start": int(self.slot.timestamp())})
        berlin = self.slot.astimezone(ZoneInfo("Europe/Berlin"))
        self.assertContains(response, berlin.strftime("%H:%M"))
        self.assertFalse(Appointment.objects.exists())

    def test_taken_slot_is_rejected(self):
        other = User.objects.create_user("other@x.com", PASSWORD)
        Appointment.objects.create(doctor=self.doctor, patient=other, start=self.slot)
        self.assertRedirects(self.book(), self.day_url)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_times_outside_free_slots_are_rejected(self):
        for start in (
            self.slot + timedelta(minutes=15),  # off the grid
            self.slot.replace(hour=20, minute=0),  # outside working hours
            self.slot - timedelta(days=30),  # in the past
            self.slot + timedelta(days=60),  # beyond the booking horizon
        ):
            with self.subTest(start=start):
                self.book(start)
        self.assertFalse(Appointment.objects.exists())

    def test_garbage_start_is_not_found(self):
        url = reverse("book", args=[self.doctor.pk])
        for value in ("", "abc", "99999999999999999999"):
            with self.subTest(value=value):
                self.assertEqual(self.client.post(url, {"start": value}).status_code, 404)

    def test_patient_cannot_be_with_two_doctors_at_once(self):
        other_doctor = make_doctor("doc2@x.com", shifts=[(d, time(9), time(12)) for d in range(7)])
        self.book()
        self.book(doctor=other_doctor)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_race_on_the_same_slot_shows_a_message_not_an_error(self):
        other = User.objects.create_user("other@x.com", PASSWORD)
        Appointment.objects.create(doctor=self.doctor, patient=other, start=self.slot)
        # pretend the slot still looked free when we checked, as in a real race
        with mock.patch("booking.views.free_slots", return_value=[self.slot]):
            response = self.book()
        self.assertRedirects(response, self.day_url)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_doctors_cannot_book(self):
        self.client.force_login(make_doctor("doc2@x.com"))
        self.assertEqual(self.book().status_code, 403)
        self.assertEqual(self.client.get(reverse("doctor_list")).status_code, 403)

    def test_non_doctor_or_inactive_doctor_is_not_found(self):
        inactive = make_doctor("gone@x.com", is_active=False)
        for user in (self.patient, inactive):
            with self.subTest(user=user):
                self.assertEqual(self.client.get(reverse("doctor_detail", args=[user.pk])).status_code, 404)

    def test_doctor_list_and_slots_page(self):
        self.assertContains(self.client.get(reverse("doctor_list")), "Greg House")
        response = self.client.get(self.day_url)
        self.assertContains(response, f"?start={int(self.slot.timestamp())}")

    def test_calendar_defaults_to_the_first_free_day(self):
        url = reverse("doctor_detail", args=[self.doctor.pk])
        context = self.client.get(url).context
        first_day = free_slots(self.doctor)[0].astimezone(self.berlin).date()
        self.assertEqual(context["selected"], first_day)
        self.assertFalse(context["requested_unavailable"])
        self.assertTrue(all(len(week) == 7 and week[0][0].weekday() == 0 for week in context["weeks"]))
        free_days = {day for week in context["weeks"] for day, free in week if free}
        self.assertEqual(free_days, set(context["slots_by_day"]))
        # a day without free times falls back to the first free day, with a note; a garbage date too
        context = self.client.get(url, {"date": "2001-01-01"}).context
        self.assertEqual((context["selected"], context["requested_unavailable"]), (first_day, True))
        self.assertEqual(self.client.get(url, {"date": "garbage"}).context["selected"], first_day)


class AppointmentListTests(TestCase):
    def setUp(self):
        self.doctor = make_doctor(first_name="Greg", last_name="House")
        self.patient = User.objects.create_user("pat@x.com", PASSWORD, first_name="Ann", last_name="Lee")
        self.other = User.objects.create_user("other@x.com", PASSWORD, first_name="Bob", last_name="Stone")
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        self.future = Appointment.objects.create(doctor=self.doctor, patient=self.patient, start=now + timedelta(days=1))
        self.past = Appointment.objects.create(doctor=self.doctor, patient=self.patient, start=now - timedelta(days=1))
        Appointment.objects.create(doctor=self.doctor, patient=self.other, start=now + timedelta(days=2))

    def test_patient_sees_own_upcoming_and_past(self):
        self.client.force_login(self.patient)
        response = self.client.get(reverse("home"))
        self.assertEqual(list(response.context["upcoming"]), [self.future])
        self.assertEqual(list(response.context["past"]), [self.past])
        self.assertNotContains(response, "Bob Stone")

    def test_doctor_sees_only_upcoming(self):
        self.client.force_login(self.doctor)
        upcoming = list(self.client.get(reverse("home")).context["upcoming"])
        self.assertEqual([a.patient for a in upcoming], [self.patient, self.other])

    def test_changing_the_schedule_keeps_booked_appointments(self):
        self.client.force_login(self.doctor)
        self.client.post(reverse("schedule"), {})
        self.assertEqual(Appointment.objects.count(), 3)


class DoubleSubmitTests(BookingBase):
    def test_second_submit_of_own_booking_is_friendly(self):
        self.book()
        response = self.book()
        self.assertRedirects(response, reverse("home"))
        self.assertEqual(Appointment.objects.count(), 1)

    def test_error_pages_use_site_layout(self):
        self.client.force_login(make_doctor("doc2@x.com"))
        self.assertContains(self.client.get(reverse("doctor_list")), "not available for your account", status_code=403)


class TimezoneEdgeTests(TestCase):
    def test_half_hour_offset_zone(self):
        # Kathmandu is UTC+5:45, so local 09:00 is 03:15 UTC.
        doctor = make_doctor(tz="Asia/Kathmandu", shifts=[(0, time(9), time(10))])
        slots = free_slots(doctor, now=utc(2027, 1, 3, 12, 0), days=2)
        self.assertEqual(slots, [utc(2027, 1, 4, 3, 15), utc(2027, 1, 4, 3, 45)])

    def test_today_is_the_doctors_local_today(self):
        # 23:00 UTC on Sunday is already Monday 08:00 in Tokyo, so Monday's shift starts "today".
        doctor = make_doctor(tz="Asia/Tokyo", shifts=[(0, time(9), time(10))])
        slots = free_slots(doctor, now=utc(2027, 1, 3, 23, 0), days=1)
        self.assertEqual(slots, [utc(2027, 1, 4, 0, 0), utc(2027, 1, 4, 0, 30)])

    def test_patient_sees_slots_under_their_own_date(self):
        # Los Angeles Monday 15:00 is Auckland Tuesday 12:00.
        doctor = make_doctor(tz="America/Los_Angeles", shifts=[(d, time(15), time(16)) for d in range(7)])
        patient = User.objects.create_user("pat@x.com", PASSWORD, timezone="Pacific/Auckland")
        self.client.force_login(patient)
        days = self.client.get(reverse("doctor_detail", args=[doctor.pk])).context["slots_by_day"]
        auckland = ZoneInfo("Pacific/Auckland")
        self.assertTrue(days)
        for day, slots in days.items():
            for slot in slots:
                self.assertEqual(slot.date(), day)
                self.assertEqual(slot.tzinfo, auckland)
                self.assertEqual((slot.hour, slot.astimezone(ZoneInfo("America/Los_Angeles")).hour), (slot.hour, 15))


class PatientOverlapTests(BookingBase):
    def test_partial_overlap_across_zones_is_rejected(self):
        kathmandu = make_doctor("ktm@x.com", tz="Asia/Kathmandu", shifts=[(d, time(0), time(23, 30)) for d in range(7)])
        utc_slot = next(s for s in free_slots(self.doctor) if s.minute == 0)
        self.book(utc_slot)
        overlapping = utc_slot + timedelta(minutes=15)  # Kathmandu slots are at :15 and :45 UTC
        self.assertIn(overlapping, free_slots(kathmandu))
        self.book(overlapping, doctor=kathmandu)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_back_to_back_appointments_are_allowed(self):
        other_doctor = make_doctor("doc2@x.com", shifts=[(d, time(9), time(12)) for d in range(7)])
        self.book(self.slot - timedelta(minutes=30))
        self.book(self.slot, doctor=other_doctor)
        self.assertEqual(Appointment.objects.count(), 2)

    def test_appointment_in_progress_is_still_upcoming(self):
        now = datetime.now(UTC)
        Appointment.objects.create(doctor=self.doctor, patient=self.patient, start=now - timedelta(minutes=10))
        self.assertEqual(len(self.client.get(reverse("home")).context["upcoming"]), 1)


class OnePerDoctorPerDayTests(BookingBase):
    def test_second_booking_with_the_same_doctor_that_day_is_rejected(self):
        self.book(self.slot - timedelta(hours=1))
        response = self.book()
        self.assertRedirects(response, self.day_url)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_other_days_and_other_doctors_stay_open(self):
        other_doctor = make_doctor("doc2@x.com", shifts=[(d, time(9), time(12)) for d in range(7)])
        self.book()
        self.book(self.slot - timedelta(days=1))
        self.book(self.slot - timedelta(hours=1), doctor=other_doctor)
        self.assertEqual(Appointment.objects.count(), 3)

    def test_booked_day_is_not_offered_on_the_doctor_page(self):
        self.book()
        context = self.client.get(self.day_url).context
        booked_day = self.slot.astimezone(self.berlin).date()
        self.assertNotIn(booked_day, context["slots_by_day"])
        self.assertTrue(context["has_booking"])
        self.assertIn(booked_day - timedelta(days=1), context["slots_by_day"])

    def test_the_day_is_the_doctors_local_day(self):
        # Doctor in UTC works 22:00-23:30 and 00:00-01:00. For the Berlin patient 23:30 UTC and
        # 00:00 UTC are the same evening, but for the doctor they are two different days.
        doctor = make_doctor(
            "night@x.com", shifts=[(d, time(22), time(23, 30)) for d in range(7)] + [(d, time(0), time(1)) for d in range(7)]
        )
        late = [s for s in free_slots(doctor) if s.hour == 23][-2]  # not the last day: the next one must be bookable
        self.book(late, doctor=doctor)
        self.book(late + timedelta(minutes=60), doctor=doctor)  # 00:00 UTC, the doctor's next day: allowed
        self.book(late - timedelta(minutes=60), doctor=doctor)  # 22:00 UTC, same doctor day: rejected
        self.assertEqual(
            sorted(Appointment.objects.values_list("start", flat=True)), [late, late + timedelta(minutes=60)]
        )

    def test_rule_is_checked_again_inside_the_transaction(self):
        Appointment.objects.create(doctor=self.doctor, patient=self.patient, start=self.slot - timedelta(hours=1))
        # pretend the earlier booking did not exist yet when the page checked, as in two tabs at once
        with mock.patch("booking.views._days_booked_with", side_effect=[set(), {self.slot.date()}]):
            self.book()
        self.assertEqual(Appointment.objects.count(), 1)


class CancelTests(BookingBase):
    def setUp(self):
        super().setUp()
        self.book()
        self.appointment = Appointment.objects.get()
        self.url = reverse("cancel_appointment", args=[self.appointment.pk])

    def test_patient_cancels_and_the_slot_is_free_again(self):
        self.assertRedirects(self.client.post(self.url), reverse("home"))
        self.assertFalse(Appointment.objects.exists())
        self.assertIn(self.slot, free_slots(self.doctor))

    def test_doctor_cancels_own_appointment(self):
        self.client.force_login(self.doctor)
        self.assertRedirects(self.client.post(self.url), reverse("home"))
        self.assertFalse(Appointment.objects.exists())

    def test_strangers_get_404(self):
        for user in (User.objects.create_user("x@x.com", PASSWORD), make_doctor("doc2@x.com")):
            with self.subTest(user=user):
                self.client.force_login(user)
                self.assertEqual(self.client.post(self.url).status_code, 404)
        self.assertTrue(Appointment.objects.exists())

    def test_started_appointment_cannot_be_cancelled(self):
        Appointment.objects.filter(pk=self.appointment.pk).update(start=timezone.now() - timedelta(minutes=10))
        self.client.post(self.url)
        self.assertTrue(Appointment.objects.exists())

    def test_get_is_not_allowed_and_anonymous_goes_to_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertTrue(Appointment.objects.exists())
        self.client.logout()
        self.assertRedirects(self.client.post(self.url), f"{reverse('login')}?next={self.url}")

    def test_same_day_can_be_booked_again_after_cancelling(self):
        self.client.post(self.url)
        self.book(self.slot - timedelta(hours=1))  # the one-per-doctor-per-day rule no longer blocks
        self.assertEqual(Appointment.objects.count(), 1)

    def test_button_is_shown_for_upcoming_only(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, self.url)
        Appointment.objects.filter(pk=self.appointment.pk).update(start=timezone.now() - timedelta(minutes=10))
        self.assertNotContains(self.client.get(reverse("home")), self.url)  # in progress: no button
        self.client.force_login(self.doctor)
        self.assertNotContains(self.client.get(reverse("home")), self.url)
