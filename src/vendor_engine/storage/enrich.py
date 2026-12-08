import logging
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.categorize.keyword import KeywordCategorizer
from vendor_engine.crawler.site import SiteResult
from vendor_engine.extraction.brands import BrandExtractor
from vendor_engine.extraction.products import ProductExtractor
from vendor_engine.normalize.name import normalize_name
from vendor_engine.schemas import Claim
from vendor_engine.storage.models import (
    Brand, Category, Product, Vendor, VendorBrand, VendorCategory, VendorProduct,
)

log = logging.getLogger(__name__)
_RANK = {"listed_on_product_page": 2, "stated_supplier": 2, "mentioned_only": 1}


@lru_cache(maxsize=1)
def _defaults():
    return KeywordCategorizer(), BrandExtractor(), ProductExtractor()


def _upsert_claim(session, vendor, protected, link_model, ref_col, ref_id, c: Claim) -> None:
    link = session.get(link_model, (vendor.id, ref_id))
    if link is None:
        session.add(link_model(vendor_id=vendor.id, **{ref_col: ref_id}, claim_type=c.claim_type,
                               confidence=c.confidence, evidence_url=c.evidence_url,
                               evidence_snippet=c.evidence_snippet))
    elif not protected and (_RANK[c.claim_type], c.confidence) > (_RANK[link.claim_type], link.confidence):
        link.claim_type, link.confidence = c.claim_type, c.confidence
        link.evidence_url, link.evidence_snippet = c.evidence_url, c.evidence_snippet


def apply_enrichment(session: Session, vendor: Vendor, site: SiteResult,
                     categorizer=None, brands=None, products=None) -> dict:
    """Classify + extract brand/product claims. Same overwrite rule as other fields: verified vendors
    only gain new rows; unverified rows are replaced only by stronger evidence."""
    if not site.page_results:
        return {"categories": 0, "brands": 0, "products": 0}
    d_cat, d_brand, d_prod = _defaults()
    categorizer, brands, products = categorizer or d_cat, brands or d_brand, products or d_prod
    protected = vendor.verification_level != "digitally_listed"
    pages = site.page_results

    cats = {c.slug: c.id for c in session.scalars(select(Category))}
    matches = categorizer.classify(pages)
    n_cat = 0
    for m in matches:
        if m.slug not in cats:
            log.warning("category %s not in database (run `vendor-engine seed`)", m.slug)
            continue
        vc = session.get(VendorCategory, (vendor.id, cats[m.slug]))
        if vc is None:
            session.add(VendorCategory(vendor_id=vendor.id, category_id=cats[m.slug],
                                       confidence=m.confidence, evidence=m.evidence))
        elif not protected and m.confidence > vc.confidence:
            vc.confidence, vc.evidence = m.confidence, m.evidence
        n_cat += 1

    claims_b = brands.extract(pages)
    for c in claims_b:
        b = session.scalar(select(Brand).where(Brand.name_normalized == c.name_normalized))
        if b is None:
            b = Brand(name_normalized=c.name_normalized, name_raw=c.name_raw)
            session.add(b)
            session.flush()
        _upsert_claim(session, vendor, protected, VendorBrand, "brand_id", b.id, c)

    own_name = vendor.name_normalized
    claims_p = [c for c in products.extract(pages) if not (own_name and normalize_name(c.name_raw) == own_name)]
    for c in claims_p:
        p = session.scalar(select(Product).where(Product.name_normalized == c.name_normalized))
        if p is None:
            p = Product(name_normalized=c.name_normalized, name_raw=c.name_raw)
            session.add(p)
            session.flush()
        _upsert_claim(session, vendor, protected, VendorProduct, "product_id", p.id, c)
    session.flush()
    return {"categories": n_cat, "brands": len(claims_b), "products": len(claims_p)}
