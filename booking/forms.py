import hmac
from zoneinfo import available_timezones

from django import forms
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm, BaseUserCreationForm, UsernameField

from .models import User

TIMEZONE_CHOICES = [(tz, tz) for tz in sorted(available_timezones())]


class SignUpForm(BaseUserCreationForm):
    email = forms.EmailField()
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    role = forms.ChoiceField(choices=User.Role.choices, widget=forms.RadioSelect, initial=User.Role.PATIENT)
    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES, initial="UTC")
    invite_code = forms.CharField(
        required=False,
        widget=forms.PasswordInput,
        help_text="Only for doctors: the invite code you got from the clinic.",
    )

    class Meta:
        model = User
        fields = ("email", "first_name", "last_name", "role", "timezone")

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(username__iexact=email).exists():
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

    def save(self, commit=True):
        user = super().save(commit=False)
        user.username = user.email
        if commit:
            user.save()
        return user


class EmailLoginForm(AuthenticationForm):
    username = UsernameField(label="Email", widget=forms.EmailInput(attrs={"autofocus": True}))

    def clean_username(self):
        return self.cleaned_data["username"].lower()


class ProfileForm(forms.ModelForm):
    timezone = forms.ChoiceField(choices=TIMEZONE_CHOICES)

    class Meta:
        model = User
        fields = ("first_name", "last_name", "timezone")
