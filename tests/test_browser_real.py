"""Exercises the real Playwright renderer against a LOCAL server serving a synthetic JS-rendered page."""
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

pytest.importorskip("playwright")
from vendor_engine.crawler.browser import PlaywrightRenderer  # noqa: E402
from vendor_engine.crawler.fetcher import Fetcher  # noqa: E402
from vendor_engine.crawler.site import crawl_site  # noqa: E402

FILLER = "Synthetic filler text. " * 20
PAGE = f"""<!-- SYNTHETIC TEST FIXTURE -->
<html><head><title>App</title><script>
document.addEventListener('DOMContentLoaded', function() {{
  document.getElementById('root').innerHTML =
    '<h1>Synthetic JS Shop</h1><a href="tel:+919845012312">Call</a><p>{FILLER}</p>';
}});
</script><script src="/a.js"></script><script src="/b.js"></script></head>
<body><div id="root"></div></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/robots.txt":
            self.send_response(404)
            self.end_headers()
            return
        body = PAGE.encode() if self.path in ("/", "/index.html") else b""
        self.send_response(200 if body else 404)
        self.send_header("content-type", "text/html" if body else "text/plain")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture
def local_site():
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/"
    srv.shutdown()


def test_real_browser_renders_js_only_page(local_site):
    try:
        cm = PlaywrightRenderer("TestBot/0.1")
        cm.__enter__()
    except Exception as e:
        pytest.skip(f"Chromium not available: {e}")
    try:
        fetcher = Fetcher("TestBot/0.1", delay=0)
        plain = crawl_site(local_site, fetcher, max_depth=0)
        assert plain.status == "failed" and plain.reason == "js_required"  # plain HTML has nothing
        rendered = crawl_site(local_site, fetcher, max_depth=0, renderer=cm)
        assert rendered.status == "ok"
        phones = [f for f in rendered.page_results[0].fields if f.name == "phone"]
        assert phones and phones[0].value_normalized == "+919845012312"
        assert phones[0].method.startswith("rendered_")
    finally:
        cm.__exit__(None, None, None)
