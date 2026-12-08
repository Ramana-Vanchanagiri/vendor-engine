"""Heuristic address extraction. Deliberately conservative: needs a 6-digit PIN plus a locality hint."""
import re

from bs4 import BeautifulSoup

from vendor_engine.extraction.locality import find_localities
from vendor_engine.normalize.address import normalize_address
from vendor_engine.schemas import ExtractedField

PIN_RE = re.compile(r"\b[1-9]\d{2}\s?\d{3}\b")
HINT_RE = re.compile(r"\b(hyderabad|secunderabad|telangana|road|rd|street|nagar|colony|plot|shop|floor|"
                     r"near|opp|opposite|lane|market|industrial|estate|main|sector|house|door)\b", re.I)
_LABEL_LINE = re.compile(r"^(?:our|registered|head|corporate|office|contact)?\s*(?:office\s+)?address(?:es)?\s*[:\-]?$", re.I)
_LABEL_PREFIX = re.compile(r"^(?:our\s+|registered\s+|head\s+)?(?:office\s+)?address\s*[:\-]\s*", re.I)
_CITIES = {"hyderabad": "Hyderabad", "secunderabad": "Secunderabad"}
_OTHER_CITIES = ["Kolkata", "Mumbai", "Chennai", "Bengaluru", "Bangalore", "Delhi", "Pune", "Surat", "Ahmedabad",
                 "Vijayawada", "Visakhapatnam", "Jaipur", "Lucknow", "Nagpur", "Coimbatore", "Kochi"]
_OTHER_CITY_RE = re.compile(r"\b(" + "|".join(_OTHER_CITIES) + r")\b", re.I)
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?91[\s-]?)?\d{5}[\s-]?\d{5}(?!\w)")
_ADDR_WORD = re.compile(r"\b(road|rd|street|nagar|colony|plot|near|opp|opposite|lane|estate|complex|"
                        r"house|bazar|bazaar|chowk|cross|building|towers?|apartments?|arcade|hyderabad|secunderabad|"
                        r"telangana|beside|behind|x road|marg|gali|enclave|residency|mansion)\b", re.I)
_LABEL_SEG = re.compile(r"^(?:visit\s+us|contact\s+information|contact\s+us|locations?|find\s+us|our\s+locations?|"
                        r"(?:registered|corporate|head|main|branch)?\s*office\s*:?|.*\b(?:location|branch)\s*:)\s*$", re.I)


def clean_address_text(raw: str) -> str:
    """Drop emails, phone numbers and heading labels that sit next to an address on a page."""
    raw = _PHONE_RE.sub("", _EMAIL_RE.sub("", raw))
    segs = [x.strip(" ,;") for x in re.split(r"\s*,\s*", raw)]
    segs = [x for x in segs if x and not _LABEL_SEG.match(x)]
    # Leading segments with no digit and no address word are page headings or the shop's own name ("Our Brands",
    # "HDF Laminate Flooring (Wooden Floor)"), not part of the address. Drop them up to the first real address part.
    while len(segs) > 1 and not (re.search(r"\d", segs[0]) or _ADDR_WORD.search(segs[0])):
        segs.pop(0)
    return ", ".join(segs)


def is_local_address(raw: str) -> bool:
    """A Telangana PIN (50xxxx) or a Hyderabad/Telangana mention, and no other region's PIN."""
    pins = [p.replace(" ", "") for p in PIN_RE.findall(raw)]
    if any(p.startswith("50") for p in pins):
        return True
    if pins:
        return False
    return any(k in raw.lower() for k in ("hyderabad", "secunderabad", "telangana"))


def address_parts(raw: str, conf: float, method: str, url: str) -> list[ExtractedField]:
    """postal_code / locality / city taken from ONE address string, so they can never disagree with it."""
    def mk(name, value, norm=None):
        return ExtractedField(name=name, value_raw=value, value_normalized=norm, confidence=conf, method=method, source_url=url)
    out: list[ExtractedField] = []
    pin = PIN_RE.search(raw)
    if pin:
        out.append(mk("postal_code", pin.group(0), pin.group(0).replace(" ", "")))
    if is_local_address(raw):
        for loc in find_localities(raw):  # in order of appearance; the first is kept as the vendor's locality
            out.append(mk("locality", loc))
        for key, city in _CITIES.items():
            if key in raw.lower():
                out.append(mk("city", city))
                break
    else:  # another region: record its city if named, and never attach a Hyderabad locality
        m = _OTHER_CITY_RE.search(raw)
        if m:
            out.append(mk("city", m.group(1).title()))
    return out


def _emit(raw: str, conf: float, method: str, url: str) -> list[ExtractedField]:
    raw = clean_address_text(normalize_address(_LABEL_PREFIX.sub("", raw.strip())))
    return [ExtractedField(name="address", value_raw=raw, confidence=conf, method=method, source_url=url)
            ] + address_parts(raw, conf, method, url)


def extract_addresses(soup: BeautifulSoup, url: str) -> list[ExtractedField]:
    fields: list[ExtractedField] = []
    seen_pins: set[str] = set()
    for tag in soup.find_all("address"):
        raw = tag.get_text(", ", strip=True)
        if raw and len(raw) < 300:
            fields += _emit(raw, 0.7, "html_address_tag", url)
            seen_pins.update(p.replace(" ", "") for p in PIN_RE.findall(raw))
    lines = [ln for ln in soup.get_text("\n", strip=True).split("\n") if ln.strip()]
    for i, line in enumerate(lines):
        m = PIN_RE.search(line)
        if not m or m.group(0).replace(" ", "") in seen_pins:
            continue
        if len(line) > 150:
            continue
        cand = [line]
        for prev in reversed(lines[max(0, i - 2): i]):  # context stops at another PIN line or long text
            if PIN_RE.search(prev) or len(prev) > 150 or _LABEL_LINE.match(prev.strip()):
                break
            if len(prev.split()) > 9 and not re.search(r"\d", prev):
                break  # a sentence of page copy (a testimonial, a slogan), not an address line  # a bare "Our Address" heading is a label, not part of the address
            cand.insert(0, prev)
        joined = ", ".join(cand)
        if HINT_RE.search(joined):
            fields += _emit(joined, 0.4, "html_text", url)
            seen_pins.add(m.group(0).replace(" ", ""))
    return fields
