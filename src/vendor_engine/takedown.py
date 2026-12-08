"""Takedown / erasure on request (e.g. a DPDP Act request). Removes collected data, keeps a domain tombstone so the
vendor is not silently re-ingested. Also purges vendors merged into this one, since merges copy data."""
from datetime import datetime, timezone

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import (
    CrawlJob, DuplicateCandidate, FieldProvenance, Vendor, VendorAddress, VendorBrand, VendorCategory,
    VendorContact, VendorExtraction, VendorProduct, VendorSource, VendorVerification,
)

_CHILDREN = (VendorContact, VendorAddress, FieldProvenance, VendorExtraction, VendorBrand, VendorProduct,
             VendorCategory, VendorVerification, CrawlJob)


class TakedownError(ValueError):
    pass


def _purge(session: Session, v: Vendor, reason: str, now: datetime) -> None:
    for m in _CHILDREN:
        session.execute(delete(m).where(m.vendor_id == v.id))
    session.execute(delete(DuplicateCandidate).where(
        or_(DuplicateCandidate.vendor_a_id == v.id, DuplicateCandidate.vendor_b_id == v.id)))
    session.execute(delete(VendorSource).where(VendorSource.vendor_id == v.id))
    for f in ("canonical_name", "name_normalized", "description", "website_url", "city", "locality",
              "postal_code", "latitude", "longitude", "hours"):
        setattr(v, f, None)
    v.business_type, v.verification_level = "unknown", "digitally_listed"
    v.status, v.removed_at, v.removal_reason = "removed", now, reason  # domain kept: blocks re-ingestion


def takedown_vendor(session: Session, vendor_id: int, reason: str) -> list[int]:
    """Returns the ids of all vendor rows purged (the vendor plus anything merged into it)."""
    if not reason.strip():
        raise TakedownError("a reason is required (who asked, and when)")
    v = session.get(Vendor, vendor_id)
    if v is None:
        raise TakedownError(f"vendor {vendor_id} not found")
    if v.status == "removed":
        raise TakedownError(f"vendor {vendor_id} is already removed")
    now, purged, queue = datetime.now(timezone.utc), [], [v]
    while queue:
        cur = queue.pop()
        queue += list(session.scalars(select(Vendor).where(Vendor.merged_into_id == cur.id,
                                                           Vendor.status != "removed")))
        _purge(session, cur, reason.strip(), now)
        purged.append(cur.id)
    session.flush()
    return purged
