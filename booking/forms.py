import hmac

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm

from .models import TIMEZONES, User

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
