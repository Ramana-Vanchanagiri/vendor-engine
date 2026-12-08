import re

from bs4 import BeautifulSoup

from vendor_engine.extraction.address import extract_addresses
from vendor_engine.extraction.contact import extract_contacts
from vendor_engine.extraction.platform import detect_platform
from vendor_engine.extraction.signals import collect_signals
from vendor_engine.extraction.structured import extract_structured
from vendor_engine.normalize.url import normalize_url
from vendor_engine.schemas import ExtractedField, PageResult

_GENERIC_TITLE = {"home", "welcome", "contact us", "contact", "about us", "about", "products", "homepage"}


def _basic(soup: BeautifulSoup, url: str) -> list[ExtractedField]:
    out: list[ExtractedField] = []

    def add(name, raw, conf, method):
        raw = re.sub(r"\s+", " ", raw).strip()
        if raw:
            out.append(ExtractedField(name=name, value_raw=raw, confidence=conf, method=method, source_url=url))

    og = soup.find("meta", property="og:site_name")
    if og and og.get("content"):
        add("business_name", og["content"], 0.7, "meta_og_site_name")
    if soup.title and soup.title.string:
        segs = [s.strip() for s in re.split(r"\s[|\-–—:]\s", soup.title.string) if s.strip()]
        segs = [s for s in segs if s.lower() not in _GENERIC_TITLE]
        for i, seg in enumerate(segs):  # every segment is a candidate; merge keeps the plausible ones
            add("business_name", seg, 0.4 if i == 0 else 0.35, "html_title")
    desc = soup.find("meta", attrs={"name": "description"})
    if desc and desc.get("content"):
        add("description", desc["content"], 0.6, "meta_description")
    return out


def extract_page(html: str, url: str) -> PageResult:
    structured = extract_structured(html, url)
    platform = detect_platform(html)
    soup = BeautifulSoup(html, "lxml")
    links = [u for a in soup.find_all("a", href=True) if (u := normalize_url(a["href"], base=url))]
    n_scripts = len(soup.find_all("script"))
    shell = bool(soup.select("#root, #__next, #app"))
    basic = _basic(soup, url)
    for t in soup(["script", "style", "noscript"]):
        t.decompose()
    text_len = len(soup.get_text(" ", strip=True))
    signals = collect_signals(soup, url)
    js_required = text_len < 200 and (n_scripts >= 3 or shell)
    if js_required:  # a shell page's <title>/meta is the app's name, not reliable business data
        basic = []
    fields = structured + basic + extract_contacts(soup, url) + extract_addresses(soup, url)
    return PageResult(url=url, fields=fields, links=links, text_len=text_len, platform=platform,
                      js_required=js_required, signals=None if js_required else signals)
