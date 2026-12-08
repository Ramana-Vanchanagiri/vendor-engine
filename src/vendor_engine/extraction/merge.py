from dataclasses import dataclass, field

from urllib.parse import urlparse

from vendor_engine.extraction.address import address_parts, is_local_address
from vendor_engine.normalize.name import matches_domain, name_candidates
from vendor_engine.schemas import ExtractedField, PageResult

SINGLE = ["business_name", "description", "address", "city", "locality", "postal_code", "latitude", "longitude", "hours"]


@dataclass
class MergedRecord:
    single: dict[str, ExtractedField] = field(default_factory=dict)
    phones: list[ExtractedField] = field(default_factory=list)
    emails: list[ExtractedField] = field(default_factory=list)
    all_fields: list[ExtractedField] = field(default_factory=list)


def _best_by_value(fields: list[ExtractedField]) -> list[ExtractedField]:
    best: dict[str, ExtractedField] = {}
    for f in fields:
        k = f.value_normalized or f.value_raw
        if k not in best or f.confidence > best[k].confidence:
            best[k] = f
    return sorted(best.values(), key=lambda f: -f.confidence)


_TITLE_METHODS = {"meta_og_site_name", "html_title"}   # SEO-prone sources; JSON-LD names are used as published
_ADDRESS_PARTS = ("postal_code", "locality", "city")


def _clean_names(fields: list[ExtractedField]) -> list[ExtractedField]:
    """Keep only plausible business names from titles; a name matching the site's own domain gets a higher confidence."""
    out: list[ExtractedField] = []
    for f in fields:
        if f.name != "business_name":
            out.append(f)
            continue
        if f.method not in _TITLE_METHODS:
            out.append(f)
            continue
        host = urlparse(f.source_url).netloc
        for cand in name_candidates(f.value_raw):
            conf = max(f.confidence, 0.6) if matches_domain(cand, host) else f.confidence
            out.append(f.model_copy(update={"value_raw": cand, "confidence": conf}))
    return out


def merge_fields(pages: list[PageResult]) -> MergedRecord:
    rec = MergedRecord(all_fields=_clean_names([f for p in pages for f in p.fields]))
    for f in rec.all_fields:  # ties keep the earliest (homepage-first) candidate
        if f.name in SINGLE and (f.name not in rec.single or f.confidence > rec.single[f.name].confidence):
            rec.single[f.name] = f
    # Address: a local (Hyderabad/Telangana) address beats a higher-confidence head office elsewhere, and the
    # PIN / locality / city come from the chosen address only, so they can never contradict it.
    addrs = [f for f in rec.all_fields if f.name == "address"]
    if addrs:
        best = addrs[0]
        for f in addrs[1:]:
            if (is_local_address(f.value_raw), f.confidence) > (is_local_address(best.value_raw), best.confidence):
                best = f
        rec.single["address"] = best
        for k in _ADDRESS_PARTS:
            rec.single.pop(k, None)
        for f in address_parts(best.value_raw, best.confidence, best.method, best.source_url):
            rec.single.setdefault(f.name, f)  # first locality in the address wins
        if not best.method.startswith("html"):  # structured data states these fields explicitly; keep them
            for f in rec.all_fields:
                if f.name in _ADDRESS_PARTS and (f.method, f.source_url) == (best.method, best.source_url):
                    rec.single[f.name] = f
    rec.phones = _best_by_value([f for f in rec.all_fields if f.name == "phone"])
    rec.emails = _best_by_value([f for f in rec.all_fields if f.name == "email"])
    return rec
