import logging
import re
import time
from dataclasses import dataclass
from typing import Callable

import httpx

from vendor_engine.crawler.ratelimit import RateLimiter
from vendor_engine.crawler.robots import RobotsCache
from vendor_engine.normalize.url import get_domain

log = logging.getLogger(__name__)
MAX_BYTES = 2_000_000


@dataclass
class FetchResult:
    url: str
    # ok | robots_blocked | blocked | http_error | timeout | non_html | too_large | offsite_redirect
    status: str
    http_status: int | None = None
    text: str | None = None
    final_url: str | None = None
    duration_ms: int | None = None
    error: str | None = None


class Fetcher:
    """Polite fetcher: robots.txt, per-domain delay, retries only for 5xx/timeouts/network errors.
    403/429 are treated as 'blocked' and never retried or bypassed."""

    def __init__(self, user_agent: str, delay: float = 2.0, timeout: float = 15.0, max_attempts: int = 3,
                 transport: httpx.BaseTransport | None = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        headers = {"User-Agent": user_agent, "Accept": "text/html,application/xhtml+xml"}
        contact = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", user_agent)
        if contact:   # the same contact, in the structured header operators' tools can read
            headers["From"] = contact.group(0)
        self.client = httpx.Client(
            headers=headers,
            timeout=timeout, follow_redirects=True, max_redirects=5, transport=transport,
        )
        self.max_attempts = max_attempts
        self._sleep = sleep
        self.limiter = RateLimiter(delay, clock=clock, sleep=sleep)
        self.robots = RobotsCache(self._raw_get, user_agent)

    def _raw_get(self, url: str) -> httpx.Response:
        self.limiter.wait(get_domain(url))
        return self.client.get(url)

    def close(self) -> None:
        self.client.close()

    def fetch(self, url: str) -> FetchResult:
        if not self.robots.can_fetch(url):
            return FetchResult(url, "robots_blocked")
        delay = self.robots.crawl_delay(url)
        domain = get_domain(url)
        attempt, started = 0, time.monotonic()
        while True:
            attempt += 1
            status, http_status, error, resp = "ok", None, None, None
            try:
                self.limiter.wait(domain, delay)
                resp = self.client.get(url)
                http_status = resp.status_code
                if http_status in (403, 429):
                    return FetchResult(url, "blocked", http_status, error=f"HTTP {http_status}",
                                       duration_ms=self._ms(started))
                if 400 <= http_status < 500:
                    return FetchResult(url, "http_error", http_status, error=f"HTTP {http_status}",
                                       duration_ms=self._ms(started))
                if http_status >= 500:
                    status, error = "http_error", f"HTTP {http_status}"
            except httpx.TimeoutException as e:
                status, error = "timeout", str(e) or "timeout"
            except httpx.HTTPError as e:
                status, error = "http_error", str(e)

            if status == "ok":
                return self._validate(url, resp, started)
            if attempt >= self.max_attempts:
                log.warning("fetch failed url=%s status=%s error=%s", url, status, error)
                return FetchResult(url, status, http_status, error=error, duration_ms=self._ms(started))
            self._sleep(2 ** (attempt - 1))

    @staticmethod
    def _ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    def _validate(self, url: str, resp: httpx.Response, started: float) -> FetchResult:
        final = str(resp.url)
        ms = self._ms(started)
        if get_domain(final) != get_domain(url):
            return FetchResult(url, "offsite_redirect", resp.status_code, final_url=final, duration_ms=ms,
                               error=f"redirected to {get_domain(final)}")
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype.lower():
            return FetchResult(url, "non_html", resp.status_code, final_url=final, duration_ms=ms,
                               error=f"content-type {ctype!r}")
        if len(resp.content) > MAX_BYTES:
            return FetchResult(url, "too_large", resp.status_code, final_url=final, duration_ms=ms)
        return FetchResult(url, "ok", resp.status_code, text=resp.text, final_url=final, duration_ms=ms)
