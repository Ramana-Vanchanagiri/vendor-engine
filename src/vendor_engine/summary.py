from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import (
    CrawlPage, CrawlRun, DuplicateCandidate, Vendor, VendorAddress, VendorBrand, VendorCategory, VendorContact,
)


def build_summary(session: Session, run_id: int | None = None) -> dict:
    run = session.get(CrawlRun, run_id) if run_id else session.scalar(
        select(CrawlRun).order_by(CrawlRun.id.desc()).limit(1))
    if run is None:
        return {"run_id": None, "vendors": [], "totals": {}}
    pages_by_vendor: dict[int, list[CrawlPage]] = {}
    for p in session.scalars(select(CrawlPage).where(CrawlPage.run_id == run.id).order_by(CrawlPage.id)):
        pages_by_vendor.setdefault(p.vendor_id, []).append(p)

    rows, totals = [], {"ok": 0, "failed": 0, "skipped_tos_review": 0}
    for vid, pages in pages_by_vendor.items():
        v = session.get(Vendor, vid)
        kinds = {c.kind for c in session.scalars(select(VendorContact).where(VendorContact.vendor_id == vid))}
        has_addr = session.scalar(select(VendorAddress.id).where(VendorAddress.vendor_id == vid).limit(1)) is not None
        if v.status == "needs_tos_review":
            status, reason = "skipped_tos_review", pages[0].status
        elif any(p.status in ("ok",) for p in pages) and (v.canonical_name or kinds or has_addr):
            status, reason = "ok", None
        else:
            status = "failed"
            reason = next((p.status for p in pages if p.status != "ok"), "no_data")
        totals[status] += 1
        n_cat = len(session.scalars(select(VendorCategory.category_id).where(VendorCategory.vendor_id == vid)).all())
        n_brand = len(session.scalars(select(VendorBrand.brand_id).where(
            VendorBrand.vendor_id == vid, VendorBrand.claim_type != "mentioned_only")).all())
        rows.append({"domain": v.domain, "categories": n_cat, "brands": n_brand, "status": status, "reason": reason,
                     "pages_ok": sum(p.status == "ok" for p in pages), "pages_total": len(pages),
                     "name": bool(v.canonical_name), "phone": "phone" in kinds, "email": "email" in kinds,
                     "address": has_addr})
    done = [r for r in rows if r["status"] == "ok"]
    keys = ("name", "phone", "email", "address", "categories", "brands")
    completeness = {k: (sum(bool(r[k]) for r in done) / len(done) if done else 0.0) for k in keys}
    pending = len(session.scalars(select(DuplicateCandidate.id).where(
        DuplicateCandidate.status == "pending")).all())
    return {"run_id": run.id, "vendors": rows, "totals": totals, "completeness": completeness,
            "pending_duplicates": pending}
