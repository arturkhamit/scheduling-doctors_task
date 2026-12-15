from zoneinfo import ZoneInfo

from django.utils import timezone


def user_timezone(get_response):
    """Render every date and time in the signed-in user's own timezone."""

    def middleware(request):
        if request.user.is_authenticated:
            timezone.activate(ZoneInfo(request.user.timezone))
        else:
            timezone.deactivate()
        return get_response(request)

    return middleware
