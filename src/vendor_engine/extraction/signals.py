import copy
import re

from bs4 import BeautifulSoup

from vendor_engine.normalize.url import normalize_url
from vendor_engine.schemas import PageSignals


def _txt(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True))


def collect_signals(soup: BeautifulSoup, url: str) -> PageSignals:
    """Works on a copy: footers are separated out so footer mentions never count as product evidence."""
    s = copy.copy(soup)
    footers = s.find_all("footer")
    footer_text = " ".join(_txt(f) for f in footers)
    for f in footers:
        f.decompose()
    meta = s.find("meta", attrs={"name": "description"})
    return PageSignals(
        title=_txt(s.title) if s.title else "",
        meta_description=(meta.get("content") or "").strip() if meta else "",
        headings=[t for h in s.find_all(["h1", "h2", "h3", "h4"]) if (t := _txt(h)) and len(t) <= 200][:80],
        list_items=[t for li in s.find_all("li") if (t := _txt(li)) and len(t) <= 120][:300],
        links=[(t, h) for a in s.find_all("a", href=True)
               if (t := _txt(a)) and len(t) <= 100 and (h := normalize_url(a["href"], base=url))][:300],
        paragraphs=[t[:1000] for p in s.find_all("p") if (t := _txt(p))][:100],
        footer_text=footer_text[:2000],
    )
