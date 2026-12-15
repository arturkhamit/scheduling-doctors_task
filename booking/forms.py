import hmac
from datetime import time

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm

from .models import TIMEZONES, User, WorkingHours

TIMEZONE_CHOICES = [(tz, tz) for tz in sorted(TIMEZONES)]


class SignUpForm(BaseUserCreationForm):
    role = forms.ChoiceField(choices=User.Role.choices, widget=forms.RadioSelect, initial=User.Role.PATIENT)
    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES, initial="UTC")
    invite_code = forms.CharField(
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "off"}),
        help_text="Only for doctors: the invite code you got from the clinic.",
    )

    class Meta:
        model = User
        fields = ("email", "first_name", "last_name", "role", "timezone")
        widgets = {
            "email": forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True}),
            "first_name": forms.TextInput(attrs={"autocomplete": "given-name"}),
            "last_name": forms.TextInput(attrs={"autocomplete": "family-name"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].required = True
        self.fields["last_name"].required = True

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(email=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("role") == User.Role.DOCTOR:
            expected = settings.DOCTOR_INVITE_CODE
            given = cleaned.get("invite_code", "")
            if not expected or not hmac.compare_digest(given.encode(), expected.encode()):
                self.add_error("invite_code", "A valid invite code is required to sign up as a doctor.")
        return cleaned


class EmailLoginForm(AuthenticationForm):
    def clean_username(self):
        return self.cleaned_data["username"].lower()


class ProfileForm(forms.ModelForm):
    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)

    class Meta:
        model = User
        fields = ("first_name", "last_name", "timezone")


# Slots start on :00 and :30, so working hours are picked from the same half-hour grid.
HALF_HOURS = [f"{h:02d}:{m:02d}" for h in range(24) for m in (0, 30)]
TIME_CHOICES = [(t, t) for t in HALF_HOURS]


BREAK_CHOICES = [("", "No break")] + TIME_CHOICES
SECOND_SHIFT_CHOICES = [("", "No second shift")] + TIME_CHOICES
SHIFT_FIELDS = ("start", "end", "break_start", "break_end")


class WorkingDayForm(forms.Form):
    """A weekday: first shift, optional second shift, each with an optional break."""

    works = forms.BooleanField(required=False)
    start = forms.ChoiceField(choices=TIME_CHOICES, initial="09:00", required=False)
    end = forms.ChoiceField(choices=TIME_CHOICES, initial="17:00", required=False)
    break_start = forms.ChoiceField(choices=BREAK_CHOICES, required=False)
    break_end = forms.ChoiceField(choices=BREAK_CHOICES, required=False)
    shift2_start = forms.ChoiceField(choices=SECOND_SHIFT_CHOICES, required=False)
    shift2_end = forms.ChoiceField(choices=SECOND_SHIFT_CHOICES, required=False)
    shift2_break_start = forms.ChoiceField(choices=BREAK_CHOICES, required=False)
    shift2_break_end = forms.ChoiceField(choices=BREAK_CHOICES, required=False)

    def __init__(self, *args, weekday, shifts=(), **kwargs):
        initial = None
        if shifts:
            initial = {"works": True}
            for prefix, shift in zip(("", "shift2_"), shifts):
                for name in SHIFT_FIELDS:
                    value = getattr(shift, name)
                    initial[prefix + name] = f"{value:%H:%M}" if value else ""
        super().__init__(*args, prefix=f"day{weekday}", initial=initial, **kwargs)
        self.weekday = weekday
        self.label = WorkingHours.Weekday(weekday).label
        if self.is_bound and self.errors:
            for name in SHIFT_FIELDS + tuple("shift2_" + n for n in SHIFT_FIELDS):
                self.fields[name].widget.attrs.update({"aria-invalid": "true", "aria-describedby": f"{self.prefix}-errors"})

    @staticmethod
    def _check_shift(name, start, end, break_start, break_end):
        """Return an error message for one shift, or None. "HH:MM" strings compare correctly as text."""
        if not start or not end:
            return f"Pick both From and To for the {name}."
        if start >= end:
            return f"The {name} must end after it starts."
        if bool(break_start) != bool(break_end):
            return f"The break in the {name} needs both From and To."
        if break_start and not (start < break_start < break_end < end):
            return f"The break must lie inside the {name}."
        return None

    def clean(self):
        cleaned = super().clean()
        cleaned["shifts"] = []
        if not cleaned.get("works"):
            return cleaned
        first = tuple(cleaned.get(n) for n in SHIFT_FIELDS)
        second = tuple(cleaned.get("shift2_" + n) for n in SHIFT_FIELDS)
        shifts = [("first shift", first)]
        if any(second):
            shifts.append(("second shift", second))
        for name, shift in shifts:
            if error := self._check_shift(name, *shift):
                raise forms.ValidationError(error)
        if len(shifts) == 2 and second[0] < first[1]:
            raise forms.ValidationError("The second shift must start after the first one ends.")
        cleaned["shifts"] = [
            {n: time.fromisoformat(v) if v else None for n, v in zip(SHIFT_FIELDS, shift)} for _, shift in shifts
        ]
        return cleaned
