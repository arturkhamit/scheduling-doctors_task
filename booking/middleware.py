from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.utils import timezone


def user_timezone(get_response):
    """Render every date and time in the signed-in user's own timezone."""

    def middleware(request):
        timezone.deactivate()
        if request.user.is_authenticated:
            try:
                timezone.activate(ZoneInfo(request.user.timezone))
            except (ZoneInfoNotFoundError, ValueError):
                pass  # bad stored value: fall back to UTC rather than break every page
        return get_response(request)

    return middleware
