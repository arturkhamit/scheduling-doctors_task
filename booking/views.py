import unicodedata
from functools import wraps
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from datetime import UTC, date, datetime, timedelta

from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.db.models import Count, Q

import logging

from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import PasswordResetForm

from . import chat, notifications, otp
from .ratelimit import client_ip, refund, too_many
from .forms import EmailLoginForm, OTPCodeForm, OTPEmailForm, ProfileForm, SignUpForm, WorkingDayForm
from .models import Appointment, Message, User, WorkingHours
from .slots import BOOKING_HORIZON_DAYS, free_slots


def home(request):
    context = {}
    if request.user.is_authenticated:
        # an appointment counts as upcoming until it is over
        cutoff = timezone.now() - Appointment.DURATION
        unread = Count("messages", filter=Q(messages__read_at__isnull=True) & ~Q(messages__sender=request.user))
        if request.user.is_doctor:
            mine = request.user.appointments_as_doctor.select_related("patient").annotate(unread=unread)
            context["upcoming"] = mine.filter(start__gt=cutoff)
            # finished ones whose chat is still open
            context["recent"] = mine.filter(
                start__lte=cutoff, start__gt=cutoff - Appointment.CHAT_OPEN_AFTER
            ).order_by("-start")
        else:
            mine = request.user.appointments_as_patient.select_related("doctor").annotate(unread=unread)
            context["upcoming"] = mine.filter(start__gt=cutoff)
            context["past"] = mine.filter(start__lte=cutoff).order_by("-start")[:20]
    return render(request, "booking/home.html", context)


class LoginView(auth_views.LoginView):
    template_name = "booking/login.html"
    authentication_form = EmailLoginForm
    redirect_authenticated_user = True

    # Only failures count. Per (email, IP) is tight, so a stranger cannot lock the owner out from
    # elsewhere; per email is loose and stops guessing one account from many addresses.
    LIMITS = (("ip", 30), ("email-ip", 10), ("email", 20))
    WINDOW = 15 * 60

    def _keys(self):
        # normalized exactly like the login form does (NFKC, then lower), so look-alike spellings
        # of one address cannot get a fresh limit each
        email = unicodedata.normalize("NFKC", self.request.POST.get("username", "")).strip().lower()[:254]
        ip = client_ip(self.request)
        values = {"ip": ip, "email-ip": f"{email}|{ip}", "email": email}
        return [(f"rl:login:{kind}:{values[kind]}", limit) for kind, limit in self.LIMITS]

    def post(self, request, *args, **kwargs):
        # each attempt is reserved atomically before the password is checked (parallel guesses
        # cannot slip past), and given back below if the login succeeds
        if any([too_many(key, limit, self.WINDOW) for key, limit in self._keys()]):  # a list: count all
            messages.error(request, TOO_MANY)
            return redirect(request.get_full_path())
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        for key, _ in self._keys():
            refund(key)
        return super().form_valid(form)


def limit_posts(name, limit, back):
    """At most `limit` POSTs a minute per user to a view; above that a message and a redirect."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method == "POST" and too_many(f"rl:{name}:user:{request.user.pk}", limit, 60):
                messages.error(request, TOO_MANY)
                return redirect(back)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def signup(request):
    if request.user.is_authenticated:
        return redirect("home")
    # also stops guessing the doctor invite code
    if request.method == "POST" and too_many(f"rl:signup:ip:{client_ip(request)}", 10, 60 * 60):
        messages.error(request, TOO_MANY)
        return redirect("signup")
    form = SignUpForm(request.POST or None)
    if form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("home")
    return render(request, "booking/signup.html", {"form": form})


@login_required
def profile(request):
    form = ProfileForm(request.POST or None, instance=request.user)
    if form.is_valid():
        form.save()
        messages.success(request, "Profile saved.")
        return redirect("profile")
    return render(request, "booking/profile.html", {"form": form})


def doctor_required(view):
    @login_required
    def wrapper(request, *args, **kwargs):
        if not request.user.is_doctor:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


@doctor_required
@limit_posts("schedule", 20, "schedule")
def schedule(request):
    shifts_by_day = {}
    for shift in request.user.working_hours.all():
        shifts_by_day.setdefault(shift.weekday, []).append(shift)
    forms = [
        WorkingDayForm(request.POST or None, weekday=day, shifts=shifts_by_day.get(day, ()))
        for day in WorkingHours.Weekday.values
    ]

    # a list, not a generator: validate every day so all errors are shown at once
    if request.method == "POST" and all([f.is_valid() for f in forms]):
        with transaction.atomic():
            request.user.working_hours.all().delete()
            WorkingHours.objects.bulk_create(
                WorkingHours(doctor=request.user, weekday=f.weekday, **shift)
                for f in forms
                for shift in f.cleaned_data["shifts"]
            )
        if request.user.working_hours.exists():
            messages.success(request, "Schedule saved.")
        else:
            messages.warning(request, "Schedule saved. You have no working days, so patients cannot book you.")
        return redirect("schedule")
    has_errors = request.method == "POST"  # reaching here after a POST means some day was invalid
    return render(request, "booking/schedule.html", {"forms": forms, "has_errors": has_errors})


def patient_required(view):
    @login_required
    def wrapper(request, *args, **kwargs):
        if request.user.is_doctor:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return wrapper


def _active_doctor(pk):
    return get_object_or_404(User, pk=pk, role=User.Role.DOCTOR, is_active=True)


@patient_required
def doctor_list(request):
    doctors = User.objects.filter(role=User.Role.DOCTOR, is_active=True).order_by("last_name", "first_name")
    return render(request, "booking/doctor_list.html", {"doctors": doctors})


def _parse_date(raw):
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


@patient_required
def doctor_detail(request, pk):
    doctor = _active_doctor(pk)
    booked_days = _days_booked_with(request.user, doctor)  # one appointment per doctor per day
    by_day = {}  # the patient's local date -> free slots, in the patient's timezone
    for slot in free_slots(doctor):
        if _doctor_day(doctor, slot) in booked_days:
            continue
        local = timezone.localtime(slot)
        by_day.setdefault(local.date(), []).append(local)

    # A calendar of whole weeks, from this week's Monday to the end of the booking horizon.
    today = timezone.localdate()
    last = max([today + timedelta(days=BOOKING_HORIZON_DAYS - 1), *by_day])
    monday = today - timedelta(days=today.weekday())
    weeks = [
        [(d, d in by_day) for d in (monday + timedelta(days=w * 7 + i) for i in range(7))]
        for w in range((last - monday).days // 7 + 1)
    ]

    requested = _parse_date(request.GET.get("date"))
    selected = requested if requested in by_day else next(iter(by_day), None)
    return render(
        request,
        "booking/doctor_detail.html",
        {
            "doctor": doctor,
            "has_booking": bool(booked_days),
            "weeks": weeks,
            "today": today,
            "slots_by_day": by_day,
            "selected": selected,
            "slots": by_day.get(selected, []),
            "requested_unavailable": requested is not None and requested != selected,
            "horizon_days": BOOKING_HORIZON_DAYS,
        },
    )


def _requested_start(request):
    """The slot start the patient picked, as an aware UTC datetime (sent as a Unix timestamp)."""
    raw = request.POST.get("start") if request.method == "POST" else request.GET.get("start")
    try:
        start = datetime.fromtimestamp(int(raw), UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        raise Http404("Unknown time slot")
    if abs(start - timezone.now()) > timedelta(days=366):  # far dates overflow when shown in a local timezone
        raise Http404("Unknown time slot")
    return start


def _back_to_day(doctor, day):
    """Back to the doctor page with the given day (a date or None) selected."""
    url = reverse("doctor_detail", args=[doctor.pk])
    return redirect(f"{url}?date={day.isoformat()}" if day else url)


def _patient_clash(patient, start):
    """Whether the patient already has an appointment overlapping a 30-minute slot at start."""
    return patient.appointments_as_patient.filter(
        start__gt=start - Appointment.DURATION, start__lt=start + Appointment.DURATION
    ).exists()


def _doctor_day(doctor, start):
    """The doctor's local working day a slot falls on."""
    return start.astimezone(doctor.tzinfo).date()


def _days_booked_with(patient, doctor):
    """The doctor's local days on which the patient already has an appointment with this doctor."""
    since = timezone.now() - timedelta(days=2)  # older ones cannot share a day with a bookable slot (even 25h DST days)
    starts = patient.appointments_as_patient.filter(doctor=doctor, start__gte=since).values_list("start", flat=True)
    return {_doctor_day(doctor, s) for s in starts}


MAX_UPCOMING = 5  # one patient cannot take a doctor's whole calendar


def _patient_conflict(patient, doctor, start):
    """Why the patient may not take this slot, or None."""
    if _patient_clash(patient, start):
        return "You already have another appointment at that time."
    if Appointment.objects.filter(patient=patient, start__gte=timezone.now()).count() >= MAX_UPCOMING:
        # checked again inside the booking transaction, so parallel requests cannot pass it
        return f"You can have at most {MAX_UPCOMING} upcoming appointments. Cancel one to book another."
    if _doctor_day(doctor, start) in _days_booked_with(patient, doctor):
        return f"You already have an appointment with {doctor} that day. You can book one appointment per doctor per day."
    return None


@patient_required
@limit_posts("book", 10, "home")
def book(request, pk):
    doctor = _active_doctor(pk)
    start = _requested_start(request)
    if request.user.appointments_as_patient.filter(doctor=doctor, start=start).exists():
        messages.info(request, "You have already booked this time.")  # e.g. a double click or a second tab
        return redirect("home")
    # The posted time is trusted only if it is one of the doctor's real free slots right now:
    # that covers working hours, breaks, the past, the booking horizon and slots already taken.
    if start not in free_slots(doctor):
        messages.error(request, "This time is no longer available. Please pick another one.")
        return _back_to_day(doctor, timezone.localdate(start))
    if problem := _patient_conflict(request.user, doctor, start):
        messages.error(request, problem)
        return _back_to_day(doctor, timezone.localdate(start))

    if request.method == "POST":
        try:
            with transaction.atomic():
                # checked again inside the transaction: two tabs booking at once
                if problem := _patient_conflict(request.user, doctor, start):
                    messages.error(request, problem)
                    return _back_to_day(doctor, timezone.localdate(start))
                appointment = Appointment.objects.create(doctor=doctor, patient=request.user, start=start)
                notifications.booked(appointment)
        except IntegrityError:  # the slot (or the patient) got booked between our check and the insert
            messages.error(request, "This time was just taken. Please pick another one.")
            return _back_to_day(doctor, timezone.localdate(start))
        messages.success(request, f"Booked with {doctor} on {timezone.localtime(start):%a %d %b %Y, %H:%M}.")
        return redirect("home")
    return render(request, "booking/book_confirm.html", {"doctor": doctor, "start": start})


@login_required
@require_POST
@limit_posts("cancel", 20, "home")
def cancel_appointment(request, pk):
    appointment = get_object_or_404(
        Appointment.objects.select_related("doctor", "patient"),
        Q(patient=request.user) | Q(doctor=request.user),
        pk=pk,
    )
    if not appointment.can_cancel:
        messages.error(request, "This appointment has already started and cannot be cancelled.")
        return redirect("home")
    other = appointment.patient if request.user == appointment.doctor else appointment.doctor
    when = timezone.localtime(appointment.start)
    appointment.delete()
    notifications.cancelled(appointment, by=request.user)
    messages.success(request, f"Cancelled the appointment with {other} on {when:%a %d %b %Y, %H:%M}.")
    return redirect("home")


@login_required
def appointment_chat(request, pk):
    """The chat of one appointment. Works as a plain form; chat.js adds live updates."""
    appointment = chat.appointment_for(request.user, pk)
    if appointment is None:
        raise Http404("No such chat")
    if request.method == "POST":
        try:
            data = chat.post_message(request.user, pk, request.POST.get("text"))
        except chat.ChatError as exc:
            messages.error(request, str(exc))
        else:
            chat.broadcast(pk, data)
        return redirect("appointment_chat", pk=pk)

    chat.mark_read(appointment, request.user)
    history = chat.latest(appointment)
    other = appointment.patient if request.user == appointment.doctor else appointment.doctor
    return render(
        request,
        "booking/chat.html",
        {
            "appointment": appointment,
            "other": other,
            "chat_messages": history,  # not "messages": that name belongs to the messages framework
            "last_id": history[-1].id if history else 0,
            "max_length": Message.MAX_LENGTH,
        },
    )


logger = logging.getLogger(__name__)
TOO_MANY = "Too many attempts. Please wait a few minutes and try again."


def _sending_too_often(request, kind, email):
    """At most 3 emails per address per 15 minutes and 10 per IP per hour, for each kind of email."""
    return too_many(f"rl:{kind}:email:{email}", 3, 15 * 60) or too_many(f"rl:{kind}:ip:{client_ip(request)}", 10, 60 * 60)


class NoStaffPasswordResetForm(PasswordResetForm):
    def get_users(self, email):
        # like sign-in by code: staff reset with `manage.py changepassword`, never through a mailbox
        return (u for u in super().get_users(email) if not u.is_staff)


class PasswordResetView(auth_views.PasswordResetView):
    form_class = NoStaffPasswordResetForm
    template_name = "booking/password_reset.html"
    email_template_name = "booking/password_reset_email.txt"
    subject_template_name = "booking/password_reset_subject.txt"

    def form_valid(self, form):
        if _sending_too_often(self.request, "reset", form.cleaned_data["email"].lower()):
            form.add_error(None, TOO_MANY)
            return self.form_invalid(form)
        try:
            return super().form_valid(form)  # Django answers the same whether or not the account exists
        except Exception:
            # logged, but answered like a success: an error shown only for real accounts would reveal them
            logger.exception("Password reset email failed")
            return redirect(self.get_success_url())


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "booking/password_reset_confirm.html"

    def form_valid(self, form):
        response = super().form_valid(form)
        # a new password also cancels sign-in codes sent before it
        self.user.login_codes.filter(used_at__isnull=True).update(used_at=timezone.now())
        return response


def otp_request(request):
    """Step 1 of signing in with a code: ask for the email and send the code."""
    if request.user.is_authenticated:
        return redirect("home")
    form = OTPEmailForm(request.POST or None)
    if form.is_valid():
        email = form.cleaned_data["email"].lower()
        if _sending_too_often(request, "otp", email):
            form.add_error(None, TOO_MANY)
        else:
            try:
                otp.send_code(email)
            except Exception:  # logged, but answered as usual: an error only for real accounts would reveal them
                logger.exception("Sign-in code email failed")
            request.session["otp_email"] = email
            # the same answer whether or not the account exists
            messages.info(request, "If an account with this email exists, we have sent it a 6-digit code.")
            return redirect("otp_verify")
    return render(request, "booking/otp_request.html", {"form": form})


def otp_verify(request):
    """Step 2: check the code and sign in."""
    email = request.session.get("otp_email")
    if request.user.is_authenticated:
        return redirect("home")
    if not email:
        return redirect("otp_request")
    form = OTPCodeForm(request.POST or None)
    if form.is_valid():
        if too_many(f"rl:otp-verify:ip:{client_ip(request)}", 20, 15 * 60) or too_many(
            f"rl:otp-verify:email:{email}", 10, 60 * 60  # caps guesses per account across many IPs
        ):
            form.add_error(None, TOO_MANY)
        elif user := otp.check_code(email, form.cleaned_data["code"]):
            request.session.pop("otp_email", None)
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")  # also rotates the session
            return redirect("home")
        else:
            form.add_error("code", "Wrong or expired code. Check the latest email, or ask for a new code.")
    return render(request, "booking/otp_verify.html", {"form": form, "email": email})
