from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from datetime import UTC, datetime
from itertools import groupby

from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .forms import ProfileForm, SignUpForm, WorkingDayForm
from .models import Appointment, User, WorkingHours
from .slots import BOOKING_HORIZON_DAYS, free_slots


def home(request):
    context = {}
    if request.user.is_authenticated:
        # an appointment counts as upcoming until it is over
        cutoff = timezone.now() - Appointment.DURATION
        if request.user.is_doctor:
            context["upcoming"] = (
                request.user.appointments_as_doctor.filter(start__gt=cutoff).select_related("patient")
            )
        else:
            mine = request.user.appointments_as_patient.select_related("doctor")
            context["upcoming"] = mine.filter(start__gt=cutoff)
            context["past"] = mine.filter(start__lte=cutoff).order_by("-start")[:20]
    return render(request, "booking/home.html", context)


def signup(request):
    if request.user.is_authenticated:
        return redirect("home")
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


@patient_required
def doctor_detail(request, pk):
    doctor = _active_doctor(pk)
    slots = [timezone.localtime(s) for s in free_slots(doctor)]  # in the patient's timezone
    days = [(day, list(day_slots)) for day, day_slots in groupby(slots, key=lambda s: s.date())]
    return render(
        request,
        "booking/doctor_detail.html",
        {"doctor": doctor, "days": days, "horizon_days": BOOKING_HORIZON_DAYS},
    )


def _requested_start(request):
    """The slot start the patient picked, as an aware UTC datetime (sent as a Unix timestamp)."""
    raw = request.POST.get("start") if request.method == "POST" else request.GET.get("start")
    try:
        return datetime.fromtimestamp(int(raw), UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        raise Http404("Unknown time slot")


def _patient_clash(patient, start):
    """Whether the patient already has an appointment overlapping a 30-minute slot at start."""
    return patient.appointments_as_patient.filter(
        start__gt=start - Appointment.DURATION, start__lt=start + Appointment.DURATION
    ).exists()


@patient_required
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
        return redirect("doctor_detail", pk=doctor.pk)
    if _patient_clash(request.user, start):
        messages.error(request, "You already have another appointment at that time.")
        return redirect("doctor_detail", pk=doctor.pk)

    if request.method == "POST":
        try:
            with transaction.atomic():
                # checked again inside the transaction: two tabs booking different doctors at once
                if _patient_clash(request.user, start):
                    raise IntegrityError("patient already busy")
                Appointment.objects.create(doctor=doctor, patient=request.user, start=start)
        except IntegrityError:  # the slot (or the patient) got booked between our check and the insert
            messages.error(request, "This time was just taken. Please pick another one.")
            return redirect("doctor_detail", pk=doctor.pk)
        messages.success(request, f"Booked with {doctor} on {timezone.localtime(start):%a %d %b %Y, %H:%M}.")
        return redirect("home")
    return render(request, "booking/book_confirm.html", {"doctor": doctor, "start": start})
