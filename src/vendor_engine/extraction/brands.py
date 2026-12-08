"""Brand claims with evidence. A brand name merely appearing in text is NOT a supplier claim."""
import re
from pathlib import Path

import yaml

from vendor_engine.categorize.textmatch import compile_terms, looks_productish
from vendor_engine.normalize.name import normalize_name
from vendor_engine.schemas import Claim, PageResult

DEFAULT_PATH = Path(__file__).resolve().parents[3] / "config" / "brands.yaml"
_DEALER_RE = re.compile(r"\b(authori[sz]ed|official)?\s*(dealers?|distributors?|stockists?|suppliers?|"
                        r"channel partners?|wholesalers?)\s+(of|for)\b", re.I)
_RANK = {"listed_on_product_page": 2, "stated_supplier": 2, "mentioned_only": 1}


def load_brands(path: Path = DEFAULT_PATH) -> list[dict]:
    return yaml.safe_load(path.read_text())["brands"]


class BrandExtractor:
    def __init__(self, brands: list[dict] | None = None):
        self._rules = [(b["name"], compile_terms([b["name"], *b.get("aliases", [])]))
                       for b in (brands if brands is not None else load_brands())]

    def extract(self, pages: list[PageResult]) -> list[Claim]:
        best: dict[str, Claim] = {}
        pages_seen: dict[str, set[str]] = {}

        def offer(name: str, ctype: str, conf: float, url: str, snippet: str):
            c = Claim(name, normalize_name(name) or name.lower(), ctype, conf, url, snippet[:200])
            pages_seen.setdefault(name, set()).add(url)
            cur = best.get(name)
            if cur is None or (_RANK[ctype], conf) > (_RANK[cur.claim_type], cur.confidence):
                best[name] = c

        for pg in pages:
            sg = pg.signals
            if sg is None:
                continue
            productish = looks_productish(pg.url)
            for name, rx in self._rules:
                for h in sg.headings:
                    if rx.search(h):
                        offer(name, *(("listed_on_product_page", 0.75) if productish
                                      else ("mentioned_only", 0.4)), pg.url, h)
                for li in sg.list_items:
                    if rx.search(li):
                        offer(name, *(("listed_on_product_page", 0.7) if productish
                                      else ("mentioned_only", 0.4)), pg.url, li)
                for text, href in sg.links:
                    if rx.search(text):
                        ok = productish or looks_productish(href)
                        offer(name, *(("listed_on_product_page", 0.65) if ok
                                      else ("mentioned_only", 0.35)), pg.url, text)
                for p in sg.paragraphs:
                    m = rx.search(p)
                    if not m:
                        continue
                    d = _DEALER_RE.search(p)
                    if d and 0 <= m.start() - d.end() <= 120:  # "authorised dealer of <brand>"
                        offer(name, "stated_supplier", 0.6, pg.url, p)
                    else:
                        offer(name, "mentioned_only", 0.3, pg.url, p)
                if rx.search(sg.footer_text):
                    offer(name, "mentioned_only", 0.15, pg.url, sg.footer_text)
        out = []
        for name, c in best.items():
            if c.claim_type != "mentioned_only":  # corroboration across pages raises confidence a little
                c.confidence = min(0.9, c.confidence + 0.1 * (len(pages_seen[name]) - 1))
            out.append(c)
        return sorted(out, key=lambda c: (-_RANK[c.claim_type], -c.confidence, c.name_raw))
