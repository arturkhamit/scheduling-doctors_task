"""Fixed-window counters in the cache (Redis when deployed, so all processes share them)."""

import logging

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)


def client_ip(request):
    """The client's address. Behind our own reverse proxy (TRUSTED_PROXIES) the direct peer is the
    proxy, so take the right-most X-Forwarded-For hop that is not a proxy; a client can prepend
    fake hops but cannot change the ones our proxy appends."""
    remote = request.META.get("REMOTE_ADDR", "")
    if remote not in settings.TRUSTED_PROXIES:
        return remote  # direct connection: the header could be forged, ignore it
    for hop in reversed(request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")):
        hop = hop.strip()
        if hop and hop not in settings.TRUSTED_PROXIES:
            return hop
    return remote


def refund(key):
    """Give back one attempt counted by too_many (e.g. the login succeeded)."""
    try:
        cache.decr(key)
    except ValueError:  # the window already expired
        pass
    except Exception:
        logger.exception("Rate limit cache unavailable")


def too_many(key, limit, window):
    """Count one attempt for `key`; True once there were more than `limit` within `window` seconds."""
    try:
        cache.add(key, 0, window)  # starts the window only if it does not exist yet
        try:
            return cache.incr(key) > limit
        except ValueError:  # the window expired between add and incr
            cache.add(key, 1, window)
            return False
    except Exception:
        # fail open: with Redis down the chat is down too and gets noticed; a limit must not turn it into a 500
        logger.exception("Rate limit cache unavailable")
        return False
