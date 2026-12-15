from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class BookingUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (("Booking", {"fields": ("role", "timezone")}),)
    list_display = ("username", "first_name", "last_name", "role", "timezone")
    list_filter = ("role",) + UserAdmin.list_filter
