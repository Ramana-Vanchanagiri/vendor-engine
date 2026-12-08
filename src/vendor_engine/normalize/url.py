import re
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

_HOST_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
_TRACKING = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "ref"}


def normalize_url(url: str, base: str | None = None) -> str | None:
    """Absolute http(s) URL with lowercase host, no fragment, no tracking params. Path is kept exactly as given."""
    url = url.strip()
    if base:
        url = urljoin(base, url)
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or not _HOST_RE.match(p.hostname.lower()):
        return None
    port = f":{p.port}" if p.port and p.port not in (80, 443) else ""
    path = p.path or "/"  # trailing slash is preserved: some sites 404 without it
    query = urlencode(sorted(
        (k, v) for k, v in parse_qsl(p.query)
        if k.lower() not in _TRACKING and not k.lower().startswith("utm_")
    ))
    return urlunsplit((p.scheme, p.hostname.lower() + port, path, query, ""))


def get_domain(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def dedupe_key(url: str) -> str:
    """Slash-insensitive key for 'have we seen this page' checks (the fetched URL keeps its own slash)."""
    return url.rstrip("/")
