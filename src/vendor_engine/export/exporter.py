from pathlib import Path

from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from vendor_engine.storage.models import (
    Brand, Category, DuplicateCandidate, FieldProvenance, Product, Vendor, VendorAddress, VendorBrand,
    VendorCategory, VendorProduct, VendorVerification,
)

KEY_FIELDS = ["business_name", "phone", "email", "address", "city", "postal_code"]
_DISCLAIMER = "Public website data; not independently verified"
_SUBMITTED = "Vendor-submitted; not independently verified"


def _category_ids(session: Session, slug: str) -> set[int]:
    cats = session.scalars(select(Category)).all()
    root = next((c for c in cats if c.slug == slug), None)
    if root is None:
        return set()
    ids, frontier = {root.id}, [root.id]
    while frontier:
        kids = [c.id for c in cats if c.parent_id in frontier and c.id not in ids]
        ids.update(kids)
        frontier = kids
    return ids


BASE_COLUMNS = [
    "vendor_id", "business_name", "website", "domain", "phones", "emails", "address", "city", "locality",
    "postal_code", "latitude", "longitude", "business_type", "verification_level", "data_origin", "source_urls",
    "last_crawled_at", "days_since_crawl", "verified_by", "verified_at", "next_verification_at",
    "name_confidence", "phone_confidence", "address_confidence", "categories",
    "brands_claimed", "brands_mentioned_only", "products_listed", "possible_duplicate", "missing_fields"]
REVIEW_COLUMNS = ["review_name_ok", "review_phone_ok", "review_address_ok", "review_categories_ok",
                  "review_brands_ok"]
_CLAIMS = ("listed_on_product_page", "stated_supplier")


def vendors_dataframe(session: Session, locality: str | None = None, verification: str | None = None,
                      category: str | None = None, review_sheet: bool = False) -> pd.DataFrame:
    q = select(Vendor).options(selectinload(Vendor.contacts), selectinload(Vendor.sources)).where(
        Vendor.status == "active")
    if locality:
        q = q.where(func.lower(Vendor.locality) == locality.lower())
    if verification:
        q = q.where(Vendor.verification_level == verification)
    if category:
        q = q.where(Vendor.id.in_(select(VendorCategory.vendor_id).where(
            VendorCategory.category_id.in_(_category_ids(session, category)))))
    vendors = session.scalars(q.order_by(Vendor.id)).all()

    conf = {(v, f): c for v, f, c in session.execute(
        select(FieldProvenance.vendor_id, FieldProvenance.field_name, func.max(FieldProvenance.confidence))
        .group_by(FieldProvenance.vendor_id, FieldProvenance.field_name))}
    addr_by_vendor: dict[int, str] = {}
    for vid, normalized in session.execute(
            select(VendorAddress.vendor_id, VendorAddress.normalized).order_by(VendorAddress.id)):
        addr_by_vendor.setdefault(vid, normalized)

    cats: dict[int, list] = {}
    for vid, name, c in session.execute(
            select(VendorCategory.vendor_id, Category.name, VendorCategory.confidence)
            .join(Category, Category.id == VendorCategory.category_id).order_by(VendorCategory.confidence.desc())):
        cats.setdefault(vid, []).append((name, c))
    brands: dict[int, list] = {}
    for vid, name, ctype, c in session.execute(
            select(VendorBrand.vendor_id, Brand.name_raw, VendorBrand.claim_type, VendorBrand.confidence)
            .join(Brand, Brand.id == VendorBrand.brand_id).order_by(VendorBrand.confidence.desc())):
        brands.setdefault(vid, []).append((name, ctype))
    prods: dict[int, list] = {}
    for vid, name, ctype in session.execute(
            select(VendorProduct.vendor_id, Product.name_raw, VendorProduct.claim_type)
            .join(Product, Product.id == VendorProduct.product_id).order_by(VendorProduct.confidence.desc())):
        prods.setdefault(vid, []).append((name, ctype))
    dup_flag = set()
    for a, b in session.execute(select(DuplicateCandidate.vendor_a_id, DuplicateCandidate.vendor_b_id)
                                .where(DuplicateCandidate.status == "pending")):
        dup_flag.update((a, b))

    latest_ver: dict[int, VendorVerification] = {}
    for rec in session.scalars(select(VendorVerification).order_by(VendorVerification.id)):
        latest_ver[rec.vendor_id] = rec  # append-only history: last row wins
    now = datetime.now(timezone.utc)

    rows = []
    for v in vendors:
        ver = latest_ver.get(v.id)
        phones = [c.value_normalized for c in v.contacts if c.kind == "phone"]
        emails = [c.value_normalized for c in v.contacts if c.kind == "email"]
        vals = {"business_name": v.canonical_name, "phone": phones, "email": emails,
                "address": addr_by_vendor.get(v.id), "city": v.city, "postal_code": v.postal_code}
        rows.append({
            "vendor_id": v.id, "business_name": v.canonical_name, "website": v.website_url, "domain": v.domain,
            "phones": "; ".join(phones), "emails": "; ".join(emails), "address": addr_by_vendor.get(v.id),
            "city": v.city, "locality": v.locality, "postal_code": v.postal_code,
            "latitude": v.latitude, "longitude": v.longitude, "business_type": v.business_type,
            "verification_level": v.verification_level,
            "data_origin": (_SUBMITTED if v.sources and all(s_.source_type == "vendor_submitted" for s_ in v.sources)
                            else _DISCLAIMER) if v.verification_level == "digitally_listed" else v.verification_level,
            "source_urls": "; ".join(s.url for s in v.sources),
            "last_crawled_at": v.last_crawled_at.isoformat() if v.last_crawled_at else None,
            "days_since_crawl": (now - v.last_crawled_at).days if v.last_crawled_at else None,
            "verified_by": ver.verified_by if ver else None,
            "verified_at": ver.verified_at.isoformat() if ver and ver.verified_at else None,
            "next_verification_at": ver.next_verification_at.date().isoformat()
            if ver and ver.next_verification_at else None,
            "name_confidence": conf.get((v.id, "business_name")),
            "phone_confidence": conf.get((v.id, "phone")),
            "address_confidence": conf.get((v.id, "address")),
            "categories": "; ".join(f"{n} ({c:.2f})" for n, c in cats.get(v.id, [])),
            "brands_claimed": "; ".join(n for n, t in brands.get(v.id, []) if t in _CLAIMS),
            "brands_mentioned_only": "; ".join(n for n, t in brands.get(v.id, []) if t not in _CLAIMS),
            "products_listed": "; ".join([n for n, t in prods.get(v.id, []) if t in _CLAIMS][:15]),
            "possible_duplicate": v.id in dup_flag,
            "missing_fields": ", ".join(k for k in KEY_FIELDS if not vals[k]),
        })
        if review_sheet:
            rows[-1].update({c: "" for c in REVIEW_COLUMNS})
    return pd.DataFrame(rows, columns=BASE_COLUMNS + (REVIEW_COLUMNS if review_sheet else []))


def write_export(df: pd.DataFrame, path: str | Path, fmt: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "csv":
        df.to_csv(path, index=False)
    elif fmt == "excel":
        df.to_excel(path, index=False)
    elif fmt == "json":
        df.to_json(path, orient="records", indent=2, force_ascii=False)
    else:
        raise ValueError(f"unknown format {fmt}")
    return path
