from datetime import timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

# 'Factory' and 'localtime' are not real places; 'localtime' even depends on the server.
TIMEZONES = frozenset(available_timezones() - {"Factory", "localtime"})


def validate_timezone(value):
    if value not in TIMEZONES:
        raise ValidationError(f"Unknown timezone: {value}")


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("Email is required")
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.update(is_staff=True, is_superuser=True)
        return self.create_user(email, password, **extra_fields)


class User(AbstractUser):
    """People sign in with their email; it is stored lowercased so it is unique regardless of case."""

    class Role(models.TextChoices):
        DOCTOR = "doctor", "Doctor"
        PATIENT = "patient", "Patient"

    username = None
    email = models.EmailField(unique=True)
    role = models.CharField(max_length=10, choices=Role.choices, default=Role.PATIENT)
    timezone = models.CharField(max_length=64, default="UTC", validators=[validate_timezone])

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["first_name", "last_name"]

    objects = UserManager()

    def save(self, *args, **kwargs):
        self.email = self.email.lower()
        super().save(*args, **kwargs)

    @property
    def tzinfo(self):
        """The user's timezone; UTC if the stored value is somehow invalid."""
        try:
            return ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            return ZoneInfo("UTC")

    @property
    def is_doctor(self):
        return self.role == self.Role.DOCTOR

    def __str__(self):
        return self.get_full_name() or self.email


def on_half_hour_grid(t):
    return t.minute in (0, 30) and not t.second and not t.microsecond


class WorkingHours(models.Model):
    """One shift on a weekday (up to two per day), with an optional break inside it.

    Times are local times in the doctor's own timezone; the schedule repeats every week.
    """

    MAX_SHIFTS_PER_DAY = 2

    class Weekday(models.IntegerChoices):
        MONDAY = 0, "Monday"
        TUESDAY = 1, "Tuesday"
        WEDNESDAY = 2, "Wednesday"
        THURSDAY = 3, "Thursday"
        FRIDAY = 4, "Friday"
        SATURDAY = 5, "Saturday"
        SUNDAY = 6, "Sunday"

    doctor = models.ForeignKey(User, on_delete=models.CASCADE, related_name="working_hours")
    weekday = models.PositiveSmallIntegerField(choices=Weekday.choices)
    start = models.TimeField()
    end = models.TimeField()
    break_start = models.TimeField(null=True, blank=True)
    break_end = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ["weekday", "start"]
        constraints = [
            models.UniqueConstraint(fields=["doctor", "weekday", "start"], name="unique_shift_start"),
            models.CheckConstraint(condition=models.Q(start__lt=models.F("end")), name="start_before_end"),
            models.CheckConstraint(
                condition=models.Q(break_start__isnull=True, break_end__isnull=True)
                | models.Q(
                    break_start__isnull=False,
                    break_end__isnull=False,
                    break_start__gt=models.F("start"),
                    break_end__gt=models.F("break_start"),
                    break_end__lt=models.F("end"),
                ),
                name="break_inside_shift",
            ),
        ]

    def clean(self):
        times = [t for t in (self.start, self.end, self.break_start, self.break_end) if t]
        if not all(on_half_hour_grid(t) for t in times):
            raise ValidationError("Working hours and breaks must start and end on :00 or :30.")
        if self.doctor_id and not self.doctor.is_doctor:
            raise ValidationError("Working hours can only belong to a doctor.")
        if self.start and self.end and self.start >= self.end:
            raise ValidationError("End time must be after start time.")
        if (self.break_start is None) != (self.break_end is None):
            raise ValidationError("A break needs both a start and an end.")
        if (
            self.start and self.end and self.break_start and self.break_end
            and not (self.start < self.break_start < self.break_end < self.end)
        ):
            raise ValidationError("A break must lie strictly inside its shift.")
        if self.doctor_id and self.start and self.end:
            siblings = WorkingHours.objects.filter(doctor_id=self.doctor_id, weekday=self.weekday).exclude(pk=self.pk)
            if siblings.filter(start__lt=self.end, end__gt=self.start).exists():
                raise ValidationError("Shifts on the same day must not overlap.")
            # the cap and the overlap rule are enforced here and in the form, not by the database
            if siblings.count() >= self.MAX_SHIFTS_PER_DAY:
                raise ValidationError(f"At most {self.MAX_SHIFTS_PER_DAY} shifts per day.")

    def __str__(self):
        text = f"{self.doctor} {self.get_weekday_display()} {self.start:%H:%M}-{self.end:%H:%M}"
        if self.break_start and self.break_end:
            text += f" (break {self.break_start:%H:%M}-{self.break_end:%H:%M})"
        return text


class Appointment(models.Model):
    """A booked 30-minute appointment. start is stored in UTC and is independent of the schedule,
    so changing working hours never removes appointments that were already booked."""

    DURATION = timedelta(minutes=30)

    doctor = models.ForeignKey(User, on_delete=models.PROTECT, related_name="appointments_as_doctor")
    patient = models.ForeignKey(User, on_delete=models.PROTECT, related_name="appointments_as_patient")
    start = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start"]
        constraints = [
            models.UniqueConstraint(fields=["doctor", "start"], name="one_patient_per_doctor_slot"),
            models.UniqueConstraint(fields=["patient", "start"], name="patient_not_twice_at_once"),
        ]

    @property
    def end(self):
        return self.start + self.DURATION

    @property
    def can_cancel(self):
        """Only appointments that have not started yet can be cancelled."""
        return self.start > timezone.now()

    CHAT_OPEN_AFTER = timedelta(days=7)

    @property
    def chat_open(self):
        """Doctor and patient can write from booking until a week after the appointment."""
        return timezone.now() < self.end + self.CHAT_OPEN_AFTER

    def __str__(self):
        return f"{self.patient} with {self.doctor} at {self.start:%Y-%m-%d %H:%M %Z}"


class Message(models.Model):
    """A chat message between the doctor and the patient of one appointment."""

    MAX_LENGTH = 2000

    appointment = models.ForeignKey(Appointment, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    text = models.TextField(max_length=MAX_LENGTH)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)  # when the other side saw it

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["appointment", "created_at"])]

    def __str__(self):
        return f"{self.sender} in chat {self.appointment_id}: {self.text[:40]}"


class LoginCode(models.Model):
    """A one-time sign-in code sent by email. Only a keyed hash of the code is stored."""

    TTL = timedelta(minutes=10)
    MAX_ATTEMPTS = 5

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="login_codes")
    code_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(auto_now_add=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)  # also set when a newer code replaces it
