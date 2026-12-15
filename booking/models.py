from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.exceptions import ValidationError
from django.db import models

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


class WorkingHours(models.Model):
    """One continuous block per weekday, in the doctor's own timezone; repeats every week."""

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

    class Meta:
        ordering = ["weekday"]
        constraints = [
            models.UniqueConstraint(fields=["doctor", "weekday"], name="one_block_per_doctor_day"),
            models.CheckConstraint(condition=models.Q(start__lt=models.F("end")), name="start_before_end"),
        ]

    def clean(self):
        for t in (self.start, self.end):
            if t and (t.minute not in (0, 30) or t.second or t.microsecond):
                raise ValidationError("Working hours must start and end on :00 or :30.")
        if self.doctor_id and not self.doctor.is_doctor:
            raise ValidationError("Working hours can only belong to a doctor.")
        if self.start and self.end and self.start >= self.end:
            raise ValidationError("End time must be after start time.")

    def __str__(self):
        return f"{self.doctor} {self.get_weekday_display()} {self.start:%H:%M}-{self.end:%H:%M}"
