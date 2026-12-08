import time
from typing import Callable


class RateLimiter:
    """Enforces a minimum delay between requests to the same domain."""

    def __init__(self, default_delay: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.default_delay = default_delay
        self._clock, self._sleep = clock, sleep
        self._last: dict[str, float] = {}

    def wait(self, domain: str, delay: float | None = None) -> None:
        d = max(self.default_delay, delay or 0)
        now = self._clock()
        last = self._last.get(domain)
        if last is not None and now - last < d:
            self._sleep(d - (now - last))
            now = self._clock()
        self._last[domain] = now
