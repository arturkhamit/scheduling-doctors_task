from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import redirect, render

from .forms import ProfileForm, SignUpForm, WorkingDayForm
from .models import WorkingHours


def home(request):
    return render(request, "booking/home.html")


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
