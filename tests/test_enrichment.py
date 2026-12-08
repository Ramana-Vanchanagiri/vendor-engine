from sqlalchemy import select

from conftest import fixture_text
from vendor_engine.categorize.keyword import KeywordCategorizer
from vendor_engine.crawler.site import PageFetch, SiteResult
from vendor_engine.extraction.brands import BrandExtractor
from vendor_engine.extraction.pipeline import extract_page
from vendor_engine.extraction.products import ProductExtractor
from vendor_engine.storage.enrich import apply_enrichment
from vendor_engine.storage.models import (
    Brand, Category, Product, Vendor, VendorBrand, VendorCategory, VendorProduct,
)
from vendor_engine.storage.repo import ingest_urls
from vendor_engine.storage.seed import seed_categories

PRODUCTS_URL = "https://synthetic-boards.example/products"


def page(fixture, url=PRODUCTS_URL):
    return extract_page(fixture_text(fixture), url)


def brands_by_type(pages):
    return {c.name_raw: c.claim_type for c in BrandExtractor().extract(pages)}


def test_categorizer_uses_location_not_just_mentions():
    m = {x.slug: x for x in KeywordCategorizer().classify([page("products_page.html")])}
    assert m["plywood"].confidence > 0.6 and "laminate" in m
    assert m["plywood"].evidence["matches"][0]["location"] in ("title", "heading")
    assert "glass" not in m  # footer-only mention is ignored
    assert all(0.3 <= x.confidence <= 1 for x in m.values())


def test_passing_mentions_do_not_categorize_a_contractor():
    m = KeywordCategorizer().classify([page("contractor_page.html", "https://synthetic-interiors.example/")])
    assert m == []


def test_multiple_categories_allowed_with_evidence():
    m = KeywordCategorizer().classify([page("products_page.html")])
    assert len(m) >= 2 and all(x.evidence["matches"] for x in m)


def test_brand_claim_types_follow_evidence():
    got = brands_by_type([page("products_page.html")])
    assert got["Greenply"] == "listed_on_product_page"     # heading on a product page
    assert got["Century Ply"] == "listed_on_product_page"  # list item on a product page
    assert got["Hettich"] == "listed_on_product_page"      # link to a /brands/ page
    assert got["Kitply"] == "stated_supplier"              # "authorised dealer of"
    assert got["Merino"] == "mentioned_only"               # passing paragraph mention
    assert got["Wilsonart"] == "mentioned_only"            # competitor reference, not a supply claim
    assert got["Formica"] == "mentioned_only" and got["Blum"] == "mentioned_only"  # footer


def test_same_content_on_non_product_page_is_not_a_supplier_claim():
    got = brands_by_type([page("products_page.html", "https://synthetic-boards.example/")])
    assert got["Greenply"] == "mentioned_only"


def test_brand_confidence_ordering_and_corroboration():
    one = {c.name_raw: c for c in BrandExtractor().extract([page("products_page.html")])}
    two = {c.name_raw: c for c in BrandExtractor().extract(
        [page("products_page.html"), page("products_page.html", "https://synthetic-boards.example/brands/x")])}
    assert one["Greenply"].confidence > one["Merino"].confidence > one["Formica"].confidence
    assert two["Greenply"].confidence > one["Greenply"].confidence  # seen on a second page


def test_products_only_from_structural_elements():
    names = {c.name_raw: c for c in ProductExtractor().extract([page("products_page.html")])}
    assert {"Greenply Marine Plywood", "Century Ply Commercial Ply 19mm", "Decorative Laminates 1mm",
            "Hettich Hinges"} <= set(names)
    assert "Plywood" not in names  # a bare category word is a category (already captured), not a product
    assert "Contact us today" not in names
    assert not any("authorised dealer" in n.lower() for n in names)  # paragraphs are never mined
    assert all(c.evidence_url == PRODUCTS_URL for c in names.values())


def make_site(url, fixture):
    return SiteResult(start_url=url, status="ok", pages=[PageFetch(url, "ok", 200)],
                      page_results=[page(fixture, url)])


def test_apply_enrichment_persists_claims_with_evidence_and_is_idempotent(session):
    seed_categories(session)
    ingest_urls(session, ["synthetic-boards.example"], {})
    v = session.scalar(select(Vendor))
    site = make_site(PRODUCTS_URL, "products_page.html")
    r1 = apply_enrichment(session, v, site)
    r2 = apply_enrichment(session, v, site)
    assert r1 == r2 and r1["categories"] >= 2
    slugs = {c.slug for c in session.scalars(select(Category).join(
        VendorCategory, VendorCategory.category_id == Category.id))}
    assert {"plywood", "laminate"} <= slugs
    vb = {b.name_raw: link for link, b in session.execute(
        select(VendorBrand, Brand).join(Brand, Brand.id == VendorBrand.brand_id))}
    assert vb["Greenply"].claim_type == "listed_on_product_page" and vb["Greenply"].evidence_url == PRODUCTS_URL
    assert vb["Formica"].claim_type == "mentioned_only"
    assert len(session.scalars(select(VendorBrand)).all()) == len(vb)  # no duplicate rows on re-run
    assert session.scalars(select(VendorProduct)).first().evidence_snippet


def test_verified_vendor_keeps_existing_claims(session):
    seed_categories(session)
    ingest_urls(session, ["synthetic-boards.example"], {})
    v = session.scalar(select(Vendor))
    v.verification_level = "contact_verified"
    b = Brand(name_normalized="greenply", name_raw="Greenply")
    session.add(b)
    session.flush()
    session.add(VendorBrand(vendor_id=v.id, brand_id=b.id, claim_type="mentioned_only", confidence=0.1))
    session.flush()
    apply_enrichment(session, v, make_site(PRODUCTS_URL, "products_page.html"))
    link = session.get(VendorBrand, (v.id, b.id))
    assert link.claim_type == "mentioned_only" and link.confidence == 0.1  # not upgraded automatically
    assert len(session.scalars(select(VendorBrand)).all()) > 1             # new brands still added for review
