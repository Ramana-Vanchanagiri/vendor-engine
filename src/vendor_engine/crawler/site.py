import logging
from dataclasses import dataclass, field
from typing import Protocol

from vendor_engine.crawler.fetcher import Fetcher
from vendor_engine.crawler.frontier import select_links
from vendor_engine.extraction.pipeline import extract_page
from vendor_engine.normalize.url import get_domain, normalize_url
from vendor_engine.schemas import PageResult

log = logging.getLogger(__name__)


class Renderer(Protocol):
    """Headless-browser fallback. Returns rendered HTML, or None if it could not render a same-site page."""

    def render(self, url: str) -> str | None: ...


def _mark_rendered(page):
    page.rendered = True
    for f in page.fields:
        f.method = f"rendered_{f.method}"  # provenance must say the value came from a rendered page
    return page


@dataclass
class PageFetch:
    url: str
    status: str          # ok|robots_blocked|blocked|http_error|timeout|non_html|too_large|offsite_redirect|
    http_status: int | None = None   # parse_empty|js_required|skipped_tos
    duration_ms: int | None = None
    error: str | None = None


@dataclass
class SiteResult:
    start_url: str
    status: str = "failed"           # ok | failed | skipped_tos_review
    reason: str | None = None
    platform: str | None = None
    pages: list[PageFetch] = field(default_factory=list)
    page_results: list[PageResult] = field(default_factory=list)


def crawl_site(start_url: str, fetcher: Fetcher, max_pages: int = 15, max_depth: int = 2,
               allowed_domains: tuple[str, ...] = (), renderer: Renderer | None = None) -> SiteResult:
    start = normalize_url(start_url) or start_url
    result = SiteResult(start_url=start)
    queue, seen = [(start, 0)], {start}
    fetched = 0
    while queue and fetched < max_pages:
        url, depth = queue.pop(0)
        fetched += 1
        fr = fetcher.fetch(url)
        pf = PageFetch(url, fr.status, fr.http_status, fr.duration_ms, fr.error)
        result.pages.append(pf)
        if fr.status != "ok":
            if depth == 0:
                result.reason = fr.status
                break
            if fr.status == "blocked":  # stop hammering a site that is pushing back
                break
            continue
        page = extract_page(fr.text, fr.final_url or url)
        if page.js_required and renderer is not None:
            # Same politeness as normal fetches: robots.txt was already checked for this URL; rate limit again.
            fetcher.limiter.wait(get_domain(url))
            html = renderer.render(fr.final_url or url)
            if html:
                rendered = extract_page(html, fr.final_url or url)
                if not rendered.js_required:
                    page = _mark_rendered(rendered)
        if depth == 0 and page.platform:
            pf.status, result.status = "skipped_tos", "skipped_tos_review"
            result.platform, result.reason = page.platform, f"hosted on {page.platform} template"
            return result  # discard content; nothing is stored from such sites
        if page.js_required:
            pf.status = "js_required"
        elif not page.fields:
            pf.status = "parse_empty"
        result.page_results.append(page)
        if depth < max_depth:
            for link in select_links(start, page.links, seen, allowed_domains):
                seen.add(link)
                queue.append((link, depth + 1))
    if any(p.fields for p in result.page_results):
        result.status = "ok"
    elif result.reason is None:
        result.reason = next((p.status for p in result.pages if p.status in ("js_required", "parse_empty")),
                             "no_data")
    return result
