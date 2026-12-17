import unittest

from django.core.cache import cache
from django.test.runner import DiscoverRunner


class Runner(DiscoverRunner):
    """Clears the cache before every test: rate-limit counters are keyed by user ids, which repeat."""

    def get_resultclass(self):
        base = super().get_resultclass() or unittest.TextTestResult

        class Result(base):
            def startTest(self, test):
                cache.clear()
                super().startTest(test)

        return Result
