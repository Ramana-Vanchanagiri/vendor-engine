from urllib.parse import urlsplit

from vendor_engine.normalize.url import dedupe_key, get_domain, normalize_url

_WEIGHTS = {"contact": 3, "about": 2, "product": 2, "brand": 2, "service": 2, "catalog": 2,
            "catalogue": 2, "location": 1, "branch": 1, "store": 1, "showroom": 1, "dealer": 1}
_SKIP_WORDS = {"login", "signin", "signup", "register", "cart", "checkout", "account", "wp-admin",
               "privacy", "terms", "cookie", "blog", "news", "feed", "wp-json", "logout", "wishlist"}
_SKIP_EXT = {".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".pdf", ".zip", ".doc", ".docx",
             ".xls", ".xlsx", ".mp4", ".mp3", ".css", ".js", ".ico", ".xml"}


def is_pdf(url: str) -> bool:
    return urlsplit(url).path.lower().endswith(".pdf")


def score_link(url: str) -> int:
    """0 = not worth crawling. Higher = more likely to hold contact/product info."""
    p = urlsplit(url)
    path = p.path.lower()
    if any(path.endswith(e) for e in _SKIP_EXT):
        return 0
    segs = [s for s in path.replace("_", "-").split("/") if s]
    tokens = {t for s in segs for t in s.split("-")} | {s for s in segs}
    if tokens & _SKIP_WORDS:
        return 0
    haystack = path + " " + p.query.lower()
    return sum(w for k, w in _WEIGHTS.items() if k in haystack)


def select_links(start_url: str, links: list[str], seen: set[str],
                 allowed_domains: tuple[str, ...] = ()) -> list[str]:
    """Same-domain (plus explicitly allowed) links, deduped, best-scoring first."""
    domains = {get_domain(start_url), *allowed_domains}
    scored: dict[str, int] = {}
    seen_keys = {dedupe_key(u) for u in seen}
    taken: set[str] = set()
    for link in links:
        url = normalize_url(link)
        if not url or get_domain(url) not in domains:
            continue
        key = dedupe_key(url)
        if key in seen_keys or key in taken:
            continue
        s = score_link(url)
        if s > 0:
            scored[url] = s
            taken.add(key)
    return sorted(scored, key=lambda u: -scored[u])
