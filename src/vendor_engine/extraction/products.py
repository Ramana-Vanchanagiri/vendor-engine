"""Product names from structural elements (headings, list items, link text) that contain a known product term.
Free-text paragraphs are never mined for product names."""
import re

from vendor_engine.categorize.textmatch import compile_terms, looks_productish, path_text
from vendor_engine.schemas import Claim, PageResult
from vendor_engine.storage.seed import load_category_config

_SEO = re.compile(r"\b(dealers?|shops?|suppliers?|manufacturers?|stores?|distributors?|wholesalers?|traders?|"
                  r"showrooms?|contractors?)\s+(in|near|at)\b|\bnear me\b|\b(best|top|leading)\b", re.I)
_ROLE = re.compile(r"\b(dealers?|suppliers?|manufacturers?|shops?|stockists?)\b", re.I)   # descriptors, not products
_GENERIC = {"products", "our products", "product", "home", "about us", "contact us", "services", "gallery"}
MAX_PRODUCTS = 100


def _clean(t: str) -> str:
    t = re.sub(r"^\s*\d+\s*[-.)]\s*", "", t)  # list numbering like "1 - Plywood"
    return re.sub(r"\s+", " ", t).strip(" -–—:|•·")


class ProductExtractor:
    def __init__(self, entries: list[dict] | None = None):
        entries = entries if entries is not None else load_category_config()
        keywords = [k for e in entries for k in e.get("keywords", [])]
        self._rx = compile_terms(keywords)
        self._bare = {k.lower() for k in keywords}  # a bare category word ("plywood") is a category, not a product

    def _ok(self, t: str) -> bool:
        return (3 <= len(t) <= 80 and len(t.split()) <= 8 and t.lower() not in _GENERIC
                and not re.search(r"[.!?]\s|\bwe\b|\bour\b|\byou\b", t, re.I) and not _SEO.search(t) and not _ROLE.search(t)
                and t.lower() not in self._bare and bool(self._rx.search(t)))

    def extract(self, pages: list[PageResult]) -> list[Claim]:
        best: dict[str, Claim] = {}
        for pg in pages:
            sg = pg.signals
            if sg is None:
                continue
            productish = looks_productish(pg.url)
            items = [(h, "heading", 0.65) for h in sg.headings] + [(li, "list_item", 0.6) for li in sg.list_items] \
                + [(t, "link", 0.55) for t, _ in sg.links]
            hrefs = {t: h for t, h in sg.links}
            for raw, kind, conf in items:
                t = _clean(raw)
                if not self._ok(t):
                    continue
                target_ok = kind == "link" and (looks_productish(hrefs[raw]) or self._rx.search(path_text(hrefs[raw])))
                listed = productish or target_ok
                ctype, c = ("listed_on_product_page", conf) if listed else ("mentioned_only", 0.3)
                key = t.lower()
                cur = best.get(key)
                if cur is None or (ctype == "listed_on_product_page", c) > (cur.claim_type == "listed_on_product_page",
                                                                            cur.confidence):
                    best[key] = Claim(t, key, ctype, c, pg.url, t)
        ranked = sorted(best.values(), key=lambda c: (c.claim_type != "listed_on_product_page", -c.confidence, c.name_raw))
        return ranked[:MAX_PRODUCTS]
