"""Detect sites hosted on third-party marketplace templates whose terms may restrict scraping."""


def detect_platform(html: str) -> str | None:
    low = html.lower()
    if "indiamart.com/terms-of-use" in low or low.count("imimg.com") >= 3:
        return "indiamart"
    return None
