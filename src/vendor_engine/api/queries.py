from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from vendor_engine.export.exporter import _category_ids
from vendor_engine.storage.models import (
    Brand, Category, FieldProvenance, Product, Vendor, VendorAddress, VendorBrand, VendorCategory, VendorContact,
    VendorProduct, VendorSource, VendorVerification,
)

_CLAIMS = ("listed_on_product_page", "stated_supplier")


def _related(session: Session, ids: list[int]) -> dict[str, dict[int, list]]:
    def grp(rows) -> dict[int, list]:
        out: dict[int, list] = {}
        for vid, *rest in rows:
            out.setdefault(vid, []).append(rest)
        return out

    return {
        "contacts": grp(session.execute(select(VendorContact.vendor_id, VendorContact.kind, VendorContact.value_normalized,
                                               VendorContact.confidence).where(VendorContact.vendor_id.in_(ids))
                                        .order_by(VendorContact.confidence.desc()))),
        "addresses": grp(session.execute(select(VendorAddress.vendor_id, VendorAddress.normalized, VendorAddress.postal_code,
                                                VendorAddress.is_branch).where(VendorAddress.vendor_id.in_(ids))
                                         .order_by(VendorAddress.id))),
        "categories": grp(session.execute(select(VendorCategory.vendor_id, Category.slug, Category.name,
                                                 VendorCategory.confidence, VendorCategory.evidence)
                                          .join(Category, Category.id == VendorCategory.category_id)
                                          .where(VendorCategory.vendor_id.in_(ids))
                                          .order_by(VendorCategory.confidence.desc()))),
        "brands": grp(session.execute(select(VendorBrand.vendor_id, Brand.name_raw, VendorBrand.claim_type,
                                             VendorBrand.confidence, VendorBrand.evidence_url, VendorBrand.evidence_snippet)
                                      .join(Brand, Brand.id == VendorBrand.brand_id)
                                      .where(VendorBrand.vendor_id.in_(ids)).order_by(VendorBrand.confidence.desc()))),
        "products": grp(session.execute(select(VendorProduct.vendor_id, Product.name_raw, VendorProduct.claim_type,
                                               VendorProduct.confidence, VendorProduct.evidence_url)
                                        .join(Product, Product.id == VendorProduct.product_id)
                                        .where(VendorProduct.vendor_id.in_(ids)).order_by(VendorProduct.confidence.desc()))),
        "sources": grp(session.execute(select(VendorSource.vendor_id, VendorSource.url, VendorSource.source_type,
                                              VendorSource.last_collected_at).where(VendorSource.vendor_id.in_(ids))
                                       .order_by(VendorSource.id))),
        "verification": grp(session.execute(select(VendorVerification.vendor_id, VendorVerification.level,
                                                   VendorVerification.verified_by, VendorVerification.verified_at,
                                                   VendorVerification.notes, VendorVerification.documents,
                                                   VendorVerification.next_verification_at)
                                            .where(VendorVerification.vendor_id.in_(ids))
                                            .order_by(VendorVerification.id))),
    }


def serialize(v: Vendor, rel: dict, detail: bool = False) -> dict[str, Any]:
    r = lambda k: rel[k].get(v.id, [])  # noqa: E731
    brands = [{"name": n, "claim_type": t, "confidence": c, "evidence_url": u, "evidence_snippet": s}
              for n, t, c, u, s in r("brands")]
    out: dict[str, Any] = {
        "id": v.id, "business_name": v.canonical_name, "website_url": v.website_url, "domain": v.domain,
        "business_type": v.business_type, "city": v.city, "locality": v.locality, "postal_code": v.postal_code,
        "latitude": v.latitude, "longitude": v.longitude, "description": v.description,
        "verification_level": v.verification_level, "status": v.status,
        "phones": [{"value": val, "confidence": c} for k, val, c in r("contacts") if k == "phone"],
        "emails": [{"value": val, "confidence": c} for k, val, c in r("contacts") if k == "email"],
        "addresses": [{"address": a, "postal_code": p, "is_branch": b} for a, p, b in r("addresses")],
        "categories": [{"slug": s, "name": n, "confidence": c} for s, n, c, _ in r("categories")],
        # Only these are supplier claims. mentioned_only brands are kept separate and must not be shown as supplied.
        "brands": [b for b in brands if b["claim_type"] in _CLAIMS],
        "brands_mentioned_only": [b["name"] for b in brands if b["claim_type"] not in _CLAIMS],
        "last_crawled_at": v.last_crawled_at, "updated_at": v.updated_at,
    }
    ver = r("verification")
    _lvl, by, at, _notes, _docs, nxt = ver[-1] if ver else (None,) * 6
    out["verification"] = {"level": v.verification_level, "verified_by": by, "verified_at": at,
                           "next_verification_at": nxt,
                           "disclaimer": "Verification confirms existence and the checked details only; it does not "
                                         "guarantee material quality, pricing or future workmanship."}
    out["data_origin"] = ("vendor_submitted" if v.sources and all(s[1] == "vendor_submitted" for s in r("sources"))
                          else "public_website") if v.verification_level == "digitally_listed" else v.verification_level
    if detail:
        out["products"] = [{"name": n, "claim_type": t, "confidence": c, "evidence_url": u} for n, t, c, u in r("products")]
        out["sources"] = [{"url": u, "source_type": t, "last_collected_at": at_} for u, t, at_ in r("sources")]
        out["category_evidence"] = {s: ev for s, _, _, ev in r("categories")}
        out["verification_history"] = [{"level": l, "verified_by": b, "verified_at": a, "notes": n, "documents": d,
                                        "next_verification_at": x} for l, b, a, n, d, x in ver]
    return out


def list_vendors(session: Session, limit: int, offset: int, category: str | None = None, locality: str | None = None,
                 verification: str | None = None, q: str | None = None, status: str = "active") -> tuple[int, list[dict]]:
    base = select(Vendor).where(Vendor.status == status)
    if locality:
        base = base.where(func.lower(Vendor.locality) == locality.lower())
    if verification:
        base = base.where(Vendor.verification_level == verification)
    if category:
        base = base.where(Vendor.id.in_(select(VendorCategory.vendor_id).where(
            VendorCategory.category_id.in_(_category_ids(session, category)))))
    if q:
        like = f"%{q.lower()}%"
        base = base.where(or_(func.lower(Vendor.canonical_name).like(like), func.lower(Vendor.domain).like(like)))
    total = session.scalar(select(func.count()).select_from(base.subquery()))
    vendors = session.scalars(base.order_by(Vendor.id).limit(limit).offset(offset)).all()
    rel = _related(session, [v.id for v in vendors]) if vendors else {k: {} for k in
        ("contacts", "addresses", "categories", "brands", "products", "sources", "verification")}
    return total, [serialize(v, rel) for v in vendors]


def vendor_detail(session: Session, vendor_id: int) -> dict | None:
    v = session.get(Vendor, vendor_id)
    if v is None:
        return None
    return serialize(v, _related(session, [v.id]), detail=True)


def provenance(session: Session, vendor_id: int, field: str | None = None) -> list[dict]:
    q = select(FieldProvenance).where(FieldProvenance.vendor_id == vendor_id).order_by(FieldProvenance.id)
    if field:
        q = q.where(FieldProvenance.field_name == field)
    return [{"field": p.field_name, "value_raw": p.value_raw, "value_normalized": p.value_normalized,
             "source_url": p.source_url, "method": p.method, "confidence": p.confidence,
             "is_vendor_provided": p.is_vendor_provided, "is_verified": p.is_verified,
             "collected_at": p.created_at} for p in session.scalars(q)]
