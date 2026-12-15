from django.utils import timezone


def user_timezone(get_response):
    """Render every date and time in the signed-in user's own timezone."""

    def middleware(request):
        timezone.deactivate()
        if request.user.is_authenticated:
            timezone.activate(request.user.tzinfo)
        return get_response(request)

    return middleware
