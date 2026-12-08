import re


def normalize_address(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw).strip()
    s = re.sub(r"\s*,\s*(,\s*)*", ", ", s)
    return s.strip(" ,")
