import re

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_ASSET_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js", "ico"}


def normalize_email(raw: str) -> str | None:
    s = raw.strip().lower()
    if s.startswith("mailto:"):
        s = s[7:]
    s = s.split("?")[0].strip()
    if not EMAIL_RE.fullmatch(s):
        return None
    if s.rsplit(".", 1)[-1] in _ASSET_TLDS:  # e.g. logo@2x.png
        return None
    return s
