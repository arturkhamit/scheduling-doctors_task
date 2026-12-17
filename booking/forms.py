import hmac
from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm

from .models import TIMEZONES, User, WorkingHours, on_half_hour_grid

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


SHIFT_FIELDS = ("start", "end", "break_start", "break_end")


def half_hour_field(initial=None):
    # step=1800 makes the browser offer only :00 and :30; the server checks it again in clean()
    widget = forms.TimeInput(format="%H:%M", attrs={"type": "time", "step": 1800, "class": "half-hour"})
    return forms.TimeField(required=False, initial=initial, widget=widget)


class WorkingDayForm(forms.Form):
    """A weekday: first shift, optional second shift, each with an optional break."""

    works = forms.BooleanField(required=False)
    start = half_hour_field("09:00")
    end = half_hour_field("17:00")
    break_start = half_hour_field()
    break_end = half_hour_field()
    shift2_start = half_hour_field()
    shift2_end = half_hour_field()
    shift2_break_start = half_hour_field()
    shift2_break_end = half_hour_field()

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

    def cells(self):
        """The time fields of the day in table order, each with its column name."""
        for prefix, shift in (("", "First shift"), ("shift2_", "Second shift")):
            for name, column in zip(SHIFT_FIELDS, ("from", "to", "break from", "break to")):
                yield self[prefix + name], f"{shift}, {column}"

    @staticmethod
    def _check_shift(name, start, end, break_start, break_end):
        """Return an error message for one shift, or None."""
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
        if not all(on_half_hour_grid(t) for _, shift in shifts for t in shift if t):
            raise forms.ValidationError("Times must be on the hour or half hour, such as 09:00 or 09:30.")
        for name, shift in shifts:
            if error := self._check_shift(name, *shift):
                raise forms.ValidationError(error)
        if len(shifts) == 2 and second[0] < first[1]:
            raise forms.ValidationError("The second shift must start after the first one ends.")
        cleaned["shifts"] = [dict(zip(SHIFT_FIELDS, shift)) for _, shift in shifts]
        return cleaned


class OTPEmailForm(forms.Form):
    email = forms.EmailField(widget=forms.EmailInput(attrs={"autocomplete": "email", "autofocus": True}))


class OTPCodeForm(forms.Form):
    code = forms.CharField(
        min_length=6,
        max_length=6,
        label="6-digit code",
        widget=forms.TextInput(
            attrs={"inputmode": "numeric", "autocomplete": "one-time-code", "pattern": "[0-9]{6}", "autofocus": True}
        ),
    )
