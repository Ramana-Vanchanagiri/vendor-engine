import httpx

from conftest import FIXTURES, fixture_text
from vendor_engine.crawler.fetcher import Fetcher
from vendor_engine.crawler.frontier import score_link, select_links
from vendor_engine.crawler.site import crawl_site
from vendor_engine.discovery.blocklist import check_blocked, load_blocklist

UA = "TestBot/0.1"


class Clock:
    def __init__(self):
        self.t, self.sleeps = 0.0, []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def make_fetcher(handler, clock=None, delay=2.0, attempts=3):
    clock = clock or Clock()
    f = Fetcher(UA, delay=delay, max_attempts=attempts, transport=httpx.MockTransport(handler),
                clock=clock.now, sleep=clock.sleep)
    return f, clock


def html(body, status=200, ctype="text/html"):
    return httpx.Response(status, text=body, headers={"content-type": ctype})


def test_robots_disallow_is_respected_and_no_request_made():
    hits = []

    def handler(req):
        hits.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=(FIXTURES / "robots_disallow.txt").read_text())
        return html("<html>ok</html>")

    f, _ = make_fetcher(handler)
    assert f.fetch("https://s.example/private/x").status == "robots_blocked"
    assert "/private/x" not in hits
    assert f.fetch("https://s.example/public").status == "ok"


def test_crawl_delay_from_robots_exceeds_default():
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text=(FIXTURES / "robots_disallow.txt").read_text())
        return html("<html>ok</html>")

    f, clock = make_fetcher(handler, delay=2.0)
    f.fetch("https://s.example/a")
    f.fetch("https://s.example/b")
    assert max(clock.sleeps) >= 4.9  # waited ~5s (Crawl-delay) between requests


def test_missing_robots_allows_but_robots_5xx_blocks():
    f, _ = make_fetcher(lambda r: httpx.Response(404) if r.url.path == "/robots.txt" else html("<html>x</html>"))
    assert f.fetch("https://a.example/").status == "ok"
    f, _ = make_fetcher(lambda r: httpx.Response(503) if r.url.path == "/robots.txt" else html("<html>x</html>"))
    assert f.fetch("https://b.example/").status == "robots_blocked"


def test_429_is_blocked_and_not_retried():
    calls = []

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        calls.append(1)
        return httpx.Response(429)

    f, _ = make_fetcher(handler)
    r = f.fetch("https://s.example/")
    assert r.status == "blocked" and len(calls) == 1


def test_5xx_retried_with_backoff_then_succeeds():
    n = {"c": 0}

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        n["c"] += 1
        return httpx.Response(503) if n["c"] < 3 else html("<html>ok</html>")

    f, clock = make_fetcher(handler)
    assert f.fetch("https://s.example/").status == "ok" and n["c"] == 3
    assert 1 in clock.sleeps and 2 in clock.sleeps


def test_persistent_5xx_gives_up_after_max_attempts():
    n = {"c": 0}

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        n["c"] += 1
        return httpx.Response(500)

    f, _ = make_fetcher(handler)
    r = f.fetch("https://s.example/")
    assert r.status == "http_error" and n["c"] == 3


def test_404_not_retried_and_non_html_and_offsite_redirect():
    def handler(req):
        p = req.url.path
        if p == "/robots.txt":
            return httpx.Response(404)
        if p == "/missing":
            return httpx.Response(404)
        if p == "/file":
            return html("%PDF", ctype="application/pdf")
        if p == "/go":
            return httpx.Response(302, headers={"location": "https://other.example/"})
        return html("<html>other</html>")

    f, _ = make_fetcher(handler)
    assert f.fetch("https://s.example/missing").status == "http_error"
    assert f.fetch("https://s.example/file").status == "non_html"
    assert f.fetch("https://s.example/go").status == "offsite_redirect"


def test_link_scoring_and_selection():
    assert score_link("https://s.example/contact-us") > score_link("https://s.example/about")
    for bad in ("https://s.example/login", "https://s.example/blog/x", "https://s.example/a.pdf",
                "https://s.example/cart", "https://s.example/random-page"):
        assert score_link(bad) == 0
    links = ["https://s.example/about", "https://www.s.example/contact-us/", "https://other.example/contact",
             "https://s.example/about", "https://s.example/blog/p"]
    sel = select_links("https://s.example/", links, seen={"https://s.example/about"})
    assert sel == ["https://www.s.example/contact-us/"]  # www same domain; seen/offsite/blog dropped; slash kept
    # slash-insensitive de-duplication: /about/ and /about are the same page
    assert select_links("https://s.example/", ["https://s.example/about/"], seen={"https://s.example/about"}) == []
    assert select_links("https://s.example/", ["https://s.example/about", "https://s.example/about/"], seen=set()) \
        == ["https://s.example/about"]


def synthetic_site_handler(req):
    p = req.url.path
    pages = {"/": "jsonld_business.html", "/contact-us": "contact_html_only.html",
             "/about": "contact_html_only.html", "/products": "jsonld_business.html"}
    if p == "/robots.txt":
        return httpx.Response(404)
    return html(fixture_text(pages[p])) if p in pages else httpx.Response(404)


def test_crawl_site_respects_limits_and_collects_fields():
    f, _ = make_fetcher(synthetic_site_handler)
    site = crawl_site("https://synthetic-plywood.example/", f, max_pages=3, max_depth=2)
    assert site.status == "ok" and len(site.pages) == 3
    urls = [p.url for p in site.pages]
    assert urls[0] == "https://synthetic-plywood.example/" and len(set(urls)) == 3
    assert not any("blog" in u or "login" in u or "other-site" in u or u.endswith(".pdf") for u in urls)


def test_crawl_depth_zero_visits_only_homepage():
    f, _ = make_fetcher(synthetic_site_handler)
    assert len(crawl_site("https://synthetic-plywood.example/", f, max_pages=10, max_depth=0).pages) == 1


def test_marketplace_hosted_site_is_skipped_and_content_discarded():
    f, _ = make_fetcher(lambda r: httpx.Response(404) if r.url.path == "/robots.txt"
                        else html(fixture_text("indiamart_template.html")))
    site = crawl_site("https://synthetic-storefront.example/", f)
    assert site.status == "skipped_tos_review" and site.platform == "indiamart"
    assert site.page_results == [] and len(site.pages) == 1 and site.pages[0].status == "skipped_tos"


def test_js_shell_reported_as_failed_js_required():
    f, _ = make_fetcher(lambda r: httpx.Response(404) if r.url.path == "/robots.txt"
                        else html(fixture_text("js_shell.html")))
    site = crawl_site("https://shell.example/", f)
    assert site.status == "failed" and site.reason == "js_required"


def test_blocklist():
    bl = load_blocklist()
    assert check_blocked("balajigypsum.com", bl) and check_blocked("www.indiamart.com", bl)
    assert check_blocked("seller.justdial.com", bl)
    for d in ("share.google", "g.page", "g.co", "google.co.in", "maps.google.com", "maps.app.goo.gl"):
        assert check_blocked(d, bl), d
    assert check_blocked("synthetic-plywood.example", bl) is None


def test_site_that_404s_without_trailing_slash_is_crawled_with_the_slash():
    """Regression (real site): links are '/contact-us/'; '/contact-us' is a 404. We must request exactly what the page links."""
    served = []

    def handler(req):
        p = req.url.path
        if p == "/robots.txt":
            return httpx.Response(404)
        served.append(p)
        if p == "/":
            return html(fixture_text("jsonld_business.html"))
        return html(fixture_text("contact_html_only.html")) if p.endswith("/") else httpx.Response(404)

    f, _ = make_fetcher(handler)
    site = crawl_site("https://synthetic-plywood.example/", f, max_pages=4, max_depth=1)
    by_url = {p.url: p.status for p in site.pages}
    assert by_url["https://synthetic-plywood.example/contact-us/"] == "ok"
    assert "/contact-us" not in served and "/contact-us/" in served
