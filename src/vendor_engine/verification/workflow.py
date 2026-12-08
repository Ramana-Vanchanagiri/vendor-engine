"""Verification levels. Append-only history in vendor_verifications; vendors.verification_level mirrors the latest."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import FieldProvenance, Vendor, VendorContact, VendorVerification

LEVELS = ("digitally_listed", "contact_verified", "field_verified")
LABELS = {"digitally_listed": "Digitally Listed", "contact_verified": "Business Contact Verified",
          "field_verified": "Field Verified"}
DEFAULT_REVERIFY_DAYS = {"contact_verified": 180, "field_verified": 365}
CONFIRMABLE = {"business_name", "phone", "email", "address", "city", "postal_code"}
DISCLAIMER = ("Verification confirms that the business exists and that the listed details were checked. "
              "It does not guarantee material quality, pricing or future workmanship.")


class VerificationError(ValueError):
    pass


@dataclass
class VerificationResult:
    verification: VendorVerification
    confirmed_rows: int


def _current_values(session: Session, v: Vendor, field: str) -> set[str]:
    if field == "business_name":
        return {v.canonical_name} if v.canonical_name else set()
    if field in ("phone", "email"):
        return {c.value_normalized for c in session.scalars(
            select(VendorContact).where(VendorContact.vendor_id == v.id, VendorContact.kind == field))}
    attr = {"city": v.city, "postal_code": v.postal_code}.get(field)
    return {attr} if attr else set()


def record_verification(session: Session, vendor_id: int, level: str, verified_by: str, notes: str,
                        documents: list[str] | None = None, confirmed_fields: list[str] | None = None,
                        next_in_days: int | None = None, now: datetime | None = None) -> VerificationResult:
    v = session.get(Vendor, vendor_id)
    if v is None:
        raise VerificationError(f"vendor {vendor_id} not found")
    if v.status != "active":
        raise VerificationError(f"vendor {vendor_id} is {v.status}; only active vendors can be verified")
    if level not in LEVELS:
        raise VerificationError(f"level must be one of {', '.join(LEVELS)}")
    if level != "digitally_listed":
        if not verified_by.strip():
            raise VerificationError("verified_by is required")
        if not notes.strip():
            raise VerificationError("notes are required (what was checked, and how)")
    confirmed_fields = confirmed_fields or []
    bad = set(confirmed_fields) - CONFIRMABLE
    if bad:
        raise VerificationError(f"cannot confirm {sorted(bad)}; allowed: {sorted(CONFIRMABLE)}")
    if confirmed_fields and level == "digitally_listed":
        raise VerificationError("digitally_listed means nothing was independently confirmed")

    now = now or datetime.now(timezone.utc)
    days = next_in_days if next_in_days is not None else DEFAULT_REVERIFY_DAYS.get(level)
    rec = VendorVerification(
        vendor_id=v.id, level=level, verified_by=verified_by.strip() or None,
        verified_at=None if level == "digitally_listed" else now, notes=notes.strip() or None,
        documents={"files": documents or [], "confirmed_fields": confirmed_fields},
        next_verification_at=now + timedelta(days=days) if days else None)
    session.add(rec)
    v.verification_level = level

    n = 0  # mark only provenance rows whose value equals what the vendor record currently holds
    for field in confirmed_fields:
        current = _current_values(session, v, field)
        for row in session.scalars(select(FieldProvenance).where(
                FieldProvenance.vendor_id == v.id, FieldProvenance.field_name == field)):
            if (row.value_normalized or row.value_raw) in current or row.value_raw in current:
                row.is_verified = True
                n += 1
    session.flush()
    return VerificationResult(rec, n)


def history(session: Session, vendor_id: int) -> list[VendorVerification]:
    return list(session.scalars(select(VendorVerification).where(VendorVerification.vendor_id == vendor_id)
                                .order_by(VendorVerification.id)))


def due_for_reverification(session: Session, now: datetime | None = None) -> list[tuple[Vendor, VendorVerification]]:
    """Vendors whose latest verification record has a next_verification_at in the past."""
    now = now or datetime.now(timezone.utc)
    out = []
    for v in session.scalars(select(Vendor).where(Vendor.status == "active",
                                                  Vendor.verification_level != "digitally_listed")):
        last = (history(session, v.id) or [None])[-1]
        if last and last.next_verification_at and last.next_verification_at <= now:
            out.append((v, last))
    return out
