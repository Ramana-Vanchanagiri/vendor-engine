import re
from urllib.parse import urlsplit


def compile_terms(terms: list[str]) -> re.Pattern | None:
    terms = [t for t in terms if t]
    if not terms:
        return None
    alt = "|".join(re.escape(t) for t in sorted(set(terms), key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alt})(?!\w)", re.I)


def path_text(url: str) -> str:
    return re.sub(r"[-_/]+", " ", urlsplit(url).path.lower()).strip()


_PRODUCTISH = ("product", "catalog", "brand", "collection", "range", "shop", "category", "item")


def looks_productish(url: str) -> bool:
    p = urlsplit(url).path.lower()
    return any(w in p for w in _PRODUCTISH)
