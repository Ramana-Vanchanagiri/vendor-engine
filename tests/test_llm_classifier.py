import json

from sqlalchemy import select

from conftest import fixture_text
from vendor_engine.categorize.keyword import KeywordCategorizer
from vendor_engine.categorize.llm import CombinedClassifier, LLMClassifier
from vendor_engine.crawler.site import PageFetch, SiteResult
from vendor_engine.extraction.pipeline import extract_page
from vendor_engine.storage.enrich import apply_enrichment
from vendor_engine.storage.models import Category, Vendor, VendorCategory
from vendor_engine.storage.repo import ingest_urls
from vendor_engine.storage.seed import seed_categories

URL = "https://synthetic-interiors.example/"


def contractor():  # keywords find nothing here, which is exactly when the LLM may be consulted
    return [extract_page(fixture_text("contractor_page.html"), URL)]


def fake(payload):
    calls = []

    def complete(prompt):
        calls.append(prompt)
        return payload if isinstance(payload, str) else json.dumps(payload)
    complete.calls = calls
    return complete


def test_valid_output_accepted_with_capped_confidence_and_quote_evidence():
    c = fake({"categories": [{"slug": "carpenters", "confidence": 0.99, "evidence_quote": "Interior Contractors in Hyderabad"}]})
    (m,) = LLMClassifier(c).classify(contractor())
    assert m.slug == "carpenters" and m.confidence == 0.7 and m.evidence == {"method": "llm", "quote": "Interior Contractors in Hyderabad"}


def test_hallucinated_quote_unknown_slug_and_bad_values_are_discarded():
    c = fake({"categories": [
        {"slug": "carpenters", "confidence": 0.9, "evidence_quote": "We build luxury yachts"},       # not in text
        {"slug": "yachts", "confidence": 0.9, "evidence_quote": "Interior Contractors"},             # unknown slug
        {"slug": "sheet-materials", "confidence": 0.9, "evidence_quote": "Interior Contractors"},   # parent, not leaf
        {"slug": "glass", "confidence": "high", "evidence_quote": "Interior Contractors"},          # bad confidence
        {"slug": "glass", "confidence": 0.1, "evidence_quote": "Interior Contractors"},             # below minimum
        "garbage"]})
    assert LLMClassifier(c).classify(contractor()) == []


def test_provider_errors_and_invalid_json_degrade_to_no_opinion():
    assert LLMClassifier(fake("not json at all")).classify(contractor()) == []

    def boom(prompt):
        raise TimeoutError("provider down")
    assert LLMClassifier(boom).classify(contractor()) == []


def test_only_structural_text_is_sent_never_contact_details():
    page = extract_page(fixture_text("jsonld_business.html"), "https://synthetic-plywood.example/")
    c = fake({"categories": []})
    LLMClassifier(c).classify([page])
    prompt = c.calls[0]
    assert "+91" not in prompt and "98765" not in prompt and "@" not in prompt and "500001" not in prompt
    assert "Synthetic Plywood Traders" in prompt  # headings/title are fine


def test_combined_uses_keywords_first_and_llm_only_as_fallback():
    c = fake({"categories": [{"slug": "carpenters", "confidence": 0.6, "evidence_quote": "Interior Contractors"}]})
    combo = CombinedClassifier(KeywordCategorizer(), LLMClassifier(c))
    products = [extract_page(fixture_text("products_page.html"), "https://synthetic-boards.example/products")]
    assert {m.slug for m in combo.classify(products)} >= {"plywood", "laminate"} and c.calls == []  # LLM not consulted
    assert [m.slug for m in combo.classify(contractor())] == ["carpenters"] and len(c.calls) == 1
    assert CombinedClassifier(KeywordCategorizer(), None).classify(contractor()) == []


def test_pluggable_into_enrichment_and_persists_llm_evidence(session):
    seed_categories(session)
    ingest_urls(session, ["synthetic-interiors.example"], {})
    v = session.scalar(select(Vendor))
    site = SiteResult(start_url=URL, status="ok", pages=[PageFetch(URL, "ok")], page_results=contractor())
    c = fake({"categories": [{"slug": "carpenters", "confidence": 0.6, "evidence_quote": "Interior Contractors"}]})
    apply_enrichment(session, v, site, categorizer=CombinedClassifier(KeywordCategorizer(), LLMClassifier(c)))
    vc = session.scalar(select(VendorCategory))
    assert vc.confidence == 0.6 and vc.evidence["method"] == "llm"
    assert session.get(Category, vc.category_id).slug == "carpenters"
