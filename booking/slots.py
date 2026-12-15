from datetime import UTC, datetime, timedelta

from django.utils import timezone

from .models import Appointment

BOOKING_HORIZON_DAYS = 14


def _real_local_time(naive, tz):
    """The aware time for a doctor's wall-clock time, or None if it does not exist (spring DST gap).
    Ambiguous times in the autumn overlap use the first occurrence (fold=0)."""
    aware = naive.replace(tzinfo=tz)
    if aware.astimezone(UTC).astimezone(tz).replace(tzinfo=None) != naive:
        return None
    return aware


def free_slots(doctor, now=None, days=BOOKING_HORIZON_DAYS):
    """Start times (UTC) of the doctor's free 30-minute slots from now until `days` local days ahead.

    Slots follow the doctor's weekly shifts in the doctor's own timezone, skip breaks,
    past times and already booked times.
    """
    now = now or timezone.now()
    tz = doctor.tzinfo
    today = now.astimezone(tz).date()
    shifts_by_weekday = {}
    for shift in doctor.working_hours.all():
        shifts_by_weekday.setdefault(shift.weekday, []).append(shift)
    taken = set(Appointment.objects.filter(doctor=doctor, start__gte=now).values_list("start", flat=True))

    slots = set()  # a set, so overlapping shifts entered outside the form cannot produce duplicates
    for offset in range(days):
        day = today + timedelta(days=offset)
        for shift in shifts_by_weekday.get(day.weekday(), ()):
            t = datetime.combine(day, shift.start)
            end = datetime.combine(day, shift.end)
            while t + Appointment.DURATION <= end:
                in_break = shift.break_start and shift.break_start <= t.time() < shift.break_end
                aware = None if in_break else _real_local_time(t, tz)
                if aware and aware > now:
                    start = aware.astimezone(UTC)
                    if start not in taken:
                        slots.add(start)
                t += Appointment.DURATION  # wall-clock steps: 09:00, 09:30, ... in the doctor's timezone
    return sorted(slots)
