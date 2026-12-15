import hmac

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


class WorkingDayForm(forms.Form):
    works = forms.BooleanField(required=False)
    start = forms.ChoiceField(choices=TIME_CHOICES, initial="09:00", required=False)
    end = forms.ChoiceField(choices=TIME_CHOICES, initial="17:00", required=False)

    def __init__(self, *args, weekday, **kwargs):
        super().__init__(*args, prefix=f"day{weekday}", **kwargs)
        self.weekday = weekday
        self.label = WorkingHours.Weekday(weekday).label
        if self.is_bound and self.errors:
            for name in ("start", "end"):
                self.fields[name].widget.attrs.update(
                    {"aria-invalid": "true", "aria-describedby": f"{self.prefix}-errors"}
                )

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get("works"):
            return cleaned
        if not cleaned.get("start") or not cleaned.get("end"):
            raise forms.ValidationError("Pick both From and To for a working day.")
        # "HH:MM" strings compare correctly as text
        if cleaned["start"] >= cleaned["end"]:
            raise forms.ValidationError("End time must be after start time.")
        return cleaned
