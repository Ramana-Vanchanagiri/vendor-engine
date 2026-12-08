import re
import unicodedata

_LEGAL = {"pvt", "private", "ltd", "limited", "llp", "llc", "inc", "co", "company", "corp",
          "corporation", "opc"}


def clean_name(raw: str) -> str:
    return re.sub(r"\s+", " ", raw).strip()


def normalize_name(raw: str) -> str | None:
    """Lowercase, punctuation-free, trailing legal suffixes removed. Used for matching only."""
    s = unicodedata.normalize("NFKC", raw).lower().replace("&", " and ")
    s = re.sub(r"[^\w\s]", " ", s)
    tokens = s.split()
    while tokens and tokens[-1] in _LEGAL:
        tokens.pop()
    return " ".join(tokens) or None


# ---- business-name cleaning: page titles are SEO headlines, not names ----
_PREFIX = re.compile(r"^(?:about(?:\s+us)?|welcome\s+to|contact(?:\s+us)?|get\s+in\s+touch\s+with|visit|home)\b[\s:\-]*", re.I)
_IN_CITY = re.compile(r"\s+in\s+(?:hyderabad|secunderabad|telangana|india)\b.*$", re.I)
_TRAIL = re.compile(r"\s+(?:location|branch|office|showroom)s?$", re.I)
_SEPARATORS = re.compile(r"\s[|\-\u2013\u2014:]\s|:\s|\s\|\s?")
_SEO = re.compile(r"\b(?:dealers?|suppliers?|manufacturers?|wholesalers?|distributors?|best|top|quality|leading|premium|"
                  r"trusted|crafted|precision|browse|products?|buy|price|prices|cheap|affordable|online|"
                  r"information|reality|dream)\b|\d+\+", re.I)
_CATEGORY_WORDS = {"marine", "water", "resistant", "waterproof", "plywood", "plywoods", "ply", "laminate", "laminates",
                   "veneer", "veneers", "commercial", "hardware", "interior", "interiors", "board", "boards", "mdf",
                   "hdhmr", "furniture", "door", "doors", "decorative", "and", "in", "the", "for", "of", "home",
                   "us", "welcome", "contact", "about", "products", "gallery", "services"}


def name_candidates(raw: str) -> list[str]:
    """Plausible business names inside a title/site-name string, in order. Returns [] when it is only SEO text."""
    out: list[str] = []
    for seg in _SEPARATORS.split(re.sub(r"\s+", " ", raw).strip()):
        seg = _PREFIX.sub("", seg.strip())
        seg = re.sub(r"\b\w*_\w*\b", "", seg)   # code-like tokens from templates ("about_us")
        seg = _IN_CITY.sub("", seg)
        seg = _TRAIL.sub("", seg).strip(" ,.-")
        if not seg or _SEO.search(seg):
            continue
        if all(t in _CATEGORY_WORDS for t in re.findall(r"[a-z]+", seg.lower())):
            continue  # only trade words ("Marine Plywood") describe what is sold, not who sells it
        if seg not in out:
            out.append(seg)
    return out


def _alnum(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def matches_domain(name: str, domain: str) -> bool:
    """True when the name is plausibly the site's own brand (e.g. 'Plylam Centre' on plylamcentre.com)."""
    from rapidfuzz import fuzz
    label = _alnum(domain.lower().removeprefix("www.").split(".")[0])
    n = _alnum(name)
    return bool(label and n) and (label in n or n in label or fuzz.partial_ratio(n, label) >= 90)
