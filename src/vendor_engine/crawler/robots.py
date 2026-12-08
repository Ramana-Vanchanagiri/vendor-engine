from typing import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx


class RobotsCache:
    """robots.txt per origin. 200 -> parse; 4xx -> allow all; 5xx/network error -> disallow (conservative)."""

    def __init__(self, fetch: Callable[[str], httpx.Response], user_agent: str):
        self._fetch, self._ua = fetch, user_agent
        self._cache: dict[str, RobotFileParser] = {}

    def _origin(self, url: str) -> str:
        p = urlsplit(url)
        return f"{p.scheme}://{p.netloc}"

    def _get(self, url: str) -> RobotFileParser:
        origin = self._origin(url)
        if origin not in self._cache:
            rp = RobotFileParser()
            try:
                r = self._fetch(origin + "/robots.txt")
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                    rp.modified()
                elif 400 <= r.status_code < 500:
                    rp.allow_all = True
                else:
                    rp.disallow_all = True
            except httpx.HTTPError:
                rp.disallow_all = True
            self._cache[origin] = rp
        return self._cache[origin]

    def can_fetch(self, url: str) -> bool:
        return self._get(url).can_fetch(self._ua, url)

    def crawl_delay(self, url: str) -> float | None:
        d = self._get(url).crawl_delay(self._ua)
        return float(d) if d is not None else None
