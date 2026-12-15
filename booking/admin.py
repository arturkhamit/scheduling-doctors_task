from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Appointment, User, WorkingHours


@admin.register(User)
class BookingUserAdmin(UserAdmin):
    ordering = ("email",)
    search_fields = ("email", "first_name", "last_name")
    list_display = ("email", "first_name", "last_name", "role", "timezone")
    list_filter = ("role",) + UserAdmin.list_filter
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name", "role", "timezone")}),
        ("Permissions", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "first_name", "last_name", "role", "timezone", "password1", "password2")}),
    )


@admin.register(WorkingHours)
class WorkingHoursAdmin(admin.ModelAdmin):
    list_display = ("doctor", "weekday", "start", "end", "break_start", "break_end")
    list_filter = ("weekday",)


@admin.register(Appointment)
class AppointmentAdmin(admin.ModelAdmin):
    list_display = ("start", "doctor", "patient", "created_at")
    list_filter = ("doctor",)
    raw_id_fields = ("doctor", "patient")
