"""JSON-LD / microdata (Schema.org) extraction. Highest-confidence source."""
import json
import logging
import re

import extruct
from bs4 import BeautifulSoup

from vendor_engine.normalize.email import normalize_email
from vendor_engine.normalize.phone import normalize_phone
from vendor_engine.schemas import ExtractedField

log = logging.getLogger(__name__)
_BUSINESS_TYPES = {"organization", "corporation", "localbusiness", "store", "generalcontractor",
                   "homeandconstructionbusiness", "hardwarestore", "furniturestore", "professionalservice"}


def _types(item: dict) -> set[str]:
    t = item.get("@type", [])
    t = [t] if isinstance(t, str) else t
    return {str(x).rsplit("/", 1)[-1].lower() for x in t}


def _is_business(item: dict) -> bool:
    ts = _types(item)
    return bool(ts & _BUSINESS_TYPES) or any(t.endswith("business") or t.endswith("store") for t in ts)


def _flatten(item, out: list[dict]) -> None:
    if isinstance(item, list):
        for i in item:
            _flatten(i, out)
    elif isinstance(item, dict):
        if "@graph" in item:
            _flatten(item["@graph"], out)
        else:
            out.append(item)


def _as_list(v) -> list:
    return v if isinstance(v, list) else ([] if v in (None, "") else [v])


def _loads_lenient(text: str):
    """Real sites ship broken JSON-LD (e.g. `"latitude": ,`). Try strict, then repair empty values and trailing
    commas. Returns None if it still cannot be parsed. Repair never invents data: empty values become null."""
    text = text.strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    repaired = re.sub(r"(:\s*)(?=[,}\]])", r"\1null", text)
    repaired = re.sub(r",(\s*[}\]])", r"\1", repaired)
    try:
        return json.loads(repaired)
    except ValueError:
        return None


def _jsonld_blocks(html: str, url: str) -> list:
    out = []
    for tag in BeautifulSoup(html, "lxml").find_all("script", type=re.compile(r"ld\+json", re.I)):
        data = _loads_lenient(tag.string or tag.get_text() or "")
        if data is None:
            log.warning("unparseable JSON-LD block skipped url=%s", url)
        else:
            out.append(data)
    return out


def extract_structured(html: str, url: str) -> list[ExtractedField]:
    items: list[tuple[str, dict]] = []
    flat: list[dict] = []
    _flatten(_jsonld_blocks(html, url), flat)  # one bad block must not discard the good ones
    items += [("jsonld", i) for i in flat]
    try:
        micro = extruct.extract(html, base_url=url, syntaxes=["microdata"], uniform=True).get("microdata", [])
        flat = []
        _flatten(micro, flat)
        items += [("microdata", i) for i in flat]
    except Exception as e:  # malformed markup must not abort the crawl
        log.warning("microdata extraction failed url=%s error=%s", url, e)
    fields: list[ExtractedField] = []

    def add(name, raw, norm, conf, method):
        fields.append(ExtractedField(name=name, value_raw=str(raw), value_normalized=norm,
                                     confidence=conf, method=method, source_url=url))

    for method, it in items:
        if not _is_business(it):
            continue
        if isinstance(it.get("name"), str) and it["name"].strip():
            add("business_name", it["name"].strip(), None, 0.9, method)
        if isinstance(it.get("description"), str) and it["description"].strip():
            add("description", it["description"].strip(), None, 0.9, method)
        for t in _as_list(it.get("telephone")):
            n = normalize_phone(str(t))
            if n:
                add("phone", t, n, 0.9, method)
        for e in _as_list(it.get("email")):
            n = normalize_email(str(e))
            if n:
                add("email", e, n, 0.9, method)
        for a in _as_list(it.get("address")):
            if isinstance(a, dict):
                parts = [a.get(k) for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode")]
                raw = ", ".join(str(p).strip() for p in parts if p)
                if raw:
                    add("address", raw, None, 0.85, method)
                if a.get("addressLocality"):
                    add("city", a["addressLocality"], None, 0.8, method)
                if a.get("postalCode"):
                    add("postal_code", a["postalCode"], str(a["postalCode"]).replace(" ", ""), 0.85, method)
            elif isinstance(a, str) and a.strip():
                add("address", a.strip(), None, 0.8, method)
        geo = it.get("geo")
        if isinstance(geo, dict) and geo.get("latitude") and geo.get("longitude"):
            try:
                add("latitude", geo["latitude"], str(float(geo["latitude"])), 0.85, method)
                add("longitude", geo["longitude"], str(float(geo["longitude"])), 0.85, method)
            except (TypeError, ValueError):
                pass
        hours = _as_list(it.get("openingHours"))
        if hours:
            add("hours", "; ".join(str(h) for h in hours), None, 0.8, method)
    return fields
