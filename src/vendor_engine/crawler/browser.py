"""Optional Playwright renderer for JavaScript-rendered sites (install with `pip install .[browser]`).
Used only as a fallback when the plain HTML page is an empty JS shell. It does not evade anything:
same User-Agent, same robots.txt check (done by the caller), same rate limit, same-site only."""
import logging

from vendor_engine.normalize.url import get_domain

log = logging.getLogger(__name__)


class PlaywrightRenderer:
    def __init__(self, user_agent: str, timeout_ms: int = 20000):
        self.user_agent, self.timeout_ms = user_agent, timeout_ms
        self._pw = self._browser = self._context = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright  # imported lazily: optional dependency

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._context = self._browser.new_context(user_agent=self.user_agent)
        # Skip heavy resources; we only need the DOM text.
        self._context.route("**/*", lambda r: r.abort()
                            if r.request.resource_type in ("image", "media", "font") else r.continue_())
        return self

    def __exit__(self, *exc):
        for obj in (self._context, self._browser):
            try:
                obj and obj.close()
            except Exception:
                pass
        if self._pw:
            self._pw.stop()

    def render(self, url: str) -> str | None:
        if self._context is None:
            raise RuntimeError("use PlaywrightRenderer as a context manager")
        page = self._context.new_page()
        try:
            resp = page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
            if resp is None or resp.status >= 400:
                return None
            if get_domain(page.url) != get_domain(url):
                log.warning("render redirected offsite url=%s final=%s", url, page.url)
                return None
            return page.content()
        except Exception as e:  # timeouts/crashes must not abort the crawl
            log.warning("render failed url=%s error=%s", url, e)
            return None
        finally:
            page.close()
