"""Deterministic keyword classifier. Confidence comes from WHERE a keyword appears, not how often:
a heading/title/URL is strong evidence, a passing paragraph mention is weak, a footer mention is almost nothing."""
import math

from vendor_engine.categorize.base import CategoryMatch
from vendor_engine.categorize.textmatch import compile_terms, path_text
from vendor_engine.schemas import PageResult
from vendor_engine.storage.seed import load_category_config

WEIGHTS = {"title": 3.0, "heading": 3.0, "url": 2.0, "link": 2.0, "meta": 2.0,
           "list_item": 1.5, "paragraph": 1.0, "footer": 0.3}
PAGE_SPECIFIC = {"title", "heading", "url", "paragraph", "meta"}  # nav/list text repeats on every page: count once


class KeywordCategorizer:
    def __init__(self, entries: list[dict] | None = None, min_confidence: float = 0.3):
        entries = entries if entries is not None else load_category_config()
        self.min_confidence = min_confidence
        self._rules = [(e["slug"], compile_terms(e.get("keywords", []))) for e in entries if e.get("keywords")]

    def classify(self, pages: list[PageResult]) -> list[CategoryMatch]:
        out = []
        for slug, rx in self._rules:
            seen: dict[tuple, dict] = {}

            def hit(loc: str, text: str, url: str):
                m = rx.search(text)
                if not m:
                    return
                key = (loc, text[:80].lower()) + ((url,) if loc in PAGE_SPECIFIC else ())
                seen.setdefault(key, {"keyword": m.group(0).lower(), "location": loc,
                                      "text": text[:120], "url": url})

            for pg in pages:
                sg = pg.signals
                if sg is None:
                    continue
                hit("url", path_text(pg.url), pg.url)
                hit("title", sg.title, pg.url)
                hit("meta", sg.meta_description, pg.url)
                for h in sg.headings:
                    hit("heading", h, pg.url)
                for t, href in sg.links:
                    hit("link", t, pg.url)
                for li in sg.list_items:
                    hit("list_item", li, pg.url)
                for p in sg.paragraphs:
                    hit("paragraph", p, pg.url)
                hit("footer", sg.footer_text, pg.url)
            if not seen:
                continue
            score = sum(WEIGHTS[e["location"]] for e in seen.values())
            conf = round(1 - math.exp(-score / 6), 3)
            if conf >= self.min_confidence:
                ev = sorted(seen.values(), key=lambda e: -WEIGHTS[e["location"]])[:10]
                out.append(CategoryMatch(slug, conf, {"score": round(score, 2), "matches": ev}))
        return sorted(out, key=lambda m: -m.confidence)
