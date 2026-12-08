"""Phone and email extraction from tel:/mailto: links and visible text."""
import re
from urllib.parse import unquote

import phonenumbers
from bs4 import BeautifulSoup

from vendor_engine.normalize.email import EMAIL_RE, normalize_email
from vendor_engine.normalize.phone import foreign_landline_area, normalize_phone
from vendor_engine.schemas import ExtractedField


def extract_contacts(soup: BeautifulSoup, url: str) -> list[ExtractedField]:
    found: dict[tuple[str, str], ExtractedField] = {}

    def add(name, raw, norm, conf, method):
        if name == "phone" and foreign_landline_area(norm):
            conf = min(conf, 0.3)  # another city's landline (a branch or head office), not the Hyderabad shop's
        key = (name, norm)
        if key not in found or found[key].confidence < conf:
            found[key] = ExtractedField(name=name, value_raw=raw, value_normalized=norm,
                                        confidence=conf, method=method, source_url=url)

    for a in soup.select('a[href^="tel:" i]'):
        raw = unquote(a["href"][4:]).strip()
        norm = normalize_phone(raw)
        if norm:
            add("phone", raw, norm, 0.8, "html_tel_link")
    for a in soup.select('a[href^="mailto:" i]'):
        raw = unquote(a["href"])[7:].split("?")[0].strip()
        norm = normalize_email(raw)
        if norm:
            add("email", raw, norm, 0.8, "html_mailto_link")

    text = soup.get_text(" ", strip=True)
    for m in phonenumbers.PhoneNumberMatcher(text, "IN"):
        norm = phonenumbers.format_number(m.number, phonenumbers.PhoneNumberFormat.E164)
        add("phone", m.raw_string, norm, 0.5, "html_text")
    for m in EMAIL_RE.finditer(text):
        norm = normalize_email(m.group(0))
        if norm:
            add("email", m.group(0), norm, 0.6, "html_text")
    return list(found.values())
