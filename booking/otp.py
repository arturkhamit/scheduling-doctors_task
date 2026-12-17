"""Sign-in with a one-time code sent by email."""

import secrets

from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from .models import LoginCode, User


def _hash(user, code):
    return salted_hmac("booking.login-code", f"{user.pk}:{code}").hexdigest()  # keyed by SECRET_KEY


def _active_user(email):
    # staff are excluded: the admin is only as safe as a mailbox otherwise
    return User.objects.filter(email=(email or "").strip().lower(), is_active=True, is_staff=False).first()


def send_code(email):
    """Email a fresh code if the account exists. The caller answers the same way either way."""
    user = _active_user(email)
    if user is None:
        return
    with transaction.atomic():
        user.login_codes.filter(used_at__isnull=True).update(used_at=timezone.now())  # a new code cancels older ones
        code = f"{secrets.randbelow(10**6):06d}"
        LoginCode.objects.create(user=user, code_hash=_hash(user, code))
    send_mail(
        "Your sign-in code",
        f"Your sign-in code is {code}.\n\nIt works once, for 10 minutes. If you did not ask for it, ignore this email.",
        None,
        [user.email],
    )


def check_code(email, code):
    """The user if the code is right and still valid, else None. A code allows MAX_ATTEMPTS tries."""
    user = _active_user(email)
    code = (code or "").strip()
    if user is None or not (len(code) == 6 and code.isdigit()):
        return None
    with transaction.atomic():
        login_code = (
            user.login_codes.filter(used_at__isnull=True, created_at__gte=timezone.now() - LoginCode.TTL)
            .order_by("-created_at")
            .first()
        )
        if login_code is None:
            return None
        # reserve one attempt atomically before comparing: parallel guesses cannot exceed the limit
        reserved = LoginCode.objects.filter(
            pk=login_code.pk, used_at__isnull=True, attempts__lt=LoginCode.MAX_ATTEMPTS
        ).update(attempts=F("attempts") + 1)
        if not reserved:
            return None
        if not constant_time_compare(login_code.code_hash, _hash(user, code)):
            return None
        # only one request can use it, even if two arrive at once
        if not LoginCode.objects.filter(pk=login_code.pk, used_at__isnull=True).update(used_at=timezone.now()):
            return None
    return user
