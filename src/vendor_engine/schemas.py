from dataclasses import dataclass, field

from pydantic import BaseModel


class ExtractedField(BaseModel):
    """One extracted data point with provenance. Missing data is never represented here."""
    name: str                    # business_name, phone, email, address, city, postal_code, ...
    value_raw: str
    value_normalized: str | None = None
    confidence: float
    method: str                  # jsonld | microdata | html_tel_link | html_mailto_link | html_text | ...
    source_url: str


@dataclass
class PageSignals:
    """Structured text signals used by the categorizer, brand and product extractors."""
    title: str = ""
    meta_description: str = ""
    headings: list[str] = field(default_factory=list)
    list_items: list[str] = field(default_factory=list)
    links: list[tuple[str, str]] = field(default_factory=list)   # (visible text, absolute href)
    paragraphs: list[str] = field(default_factory=list)          # non-footer paragraphs
    footer_text: str = ""


@dataclass
class Claim:
    """A brand/product claim with evidence. claim_type: listed_on_product_page | stated_supplier | mentioned_only."""
    name_raw: str
    name_normalized: str
    claim_type: str
    confidence: float
    evidence_url: str
    evidence_snippet: str


@dataclass
class PageResult:
    url: str
    fields: list[ExtractedField] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    text_len: int = 0
    platform: str | None = None      # e.g. "indiamart" when hosted on a marketplace template
    js_required: bool = False
    signals: PageSignals | None = None
    rendered: bool = False           # True when produced by the headless-browser fallback
