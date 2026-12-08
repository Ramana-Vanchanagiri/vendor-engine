from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import (
    DuplicateCandidate, Vendor, VendorAddress, VendorBrand, VendorCategory, VendorContact, VendorProduct,
    VendorSource,
)

_LEVEL = {"digitally_listed": 0, "contact_verified": 1, "field_verified": 2}
_FILL = ["canonical_name", "name_normalized", "description", "city", "locality", "postal_code",
         "latitude", "longitude", "hours"]


def pending_candidates(session: Session) -> list[DuplicateCandidate]:
    q = select(DuplicateCandidate).where(DuplicateCandidate.status == "pending").order_by(
        DuplicateCandidate.score.desc(), DuplicateCandidate.id)
    out = []
    for c in session.scalars(q):
        a, b = session.get(Vendor, c.vendor_a_id), session.get(Vendor, c.vendor_b_id)
        if a.status == "active" and b.status == "active":  # skip pairs invalidated by an earlier merge
            out.append(c)
    return out


def _richness(session: Session, v: Vendor) -> int:
    n = sum(getattr(v, f) is not None for f in _FILL)
    n += len(session.scalars(select(VendorContact.id).where(VendorContact.vendor_id == v.id)).all())
    return n


def choose_winner(session: Session, a: Vendor, b: Vendor) -> tuple[Vendor, Vendor]:
    key = lambda v: (_LEVEL.get(v.verification_level, 0), _richness(session, v), -v.id)
    return (a, b) if key(a) >= key(b) else (b, a)


def _copy_children(session: Session, win: Vendor, lose: Vendor) -> None:
    """Copy (never move) the loser's data onto the winner; the loser's rows stay intact, so a merge is auditable."""
    have = {(c.kind, c.value_normalized) for c in session.scalars(
        select(VendorContact).where(VendorContact.vendor_id == win.id))}
    for c in session.scalars(select(VendorContact).where(VendorContact.vendor_id == lose.id)):
        if (c.kind, c.value_normalized) not in have:
            session.add(VendorContact(vendor_id=win.id, kind=c.kind, value_raw=c.value_raw,
                                      value_normalized=c.value_normalized, source_id=c.source_id,
                                      confidence=c.confidence))
    have_a = {(a.normalized or a.raw).lower() for a in session.scalars(
        select(VendorAddress).where(VendorAddress.vendor_id == win.id))}
    for a in session.scalars(select(VendorAddress).where(VendorAddress.vendor_id == lose.id)):
        if (a.normalized or a.raw).lower() not in have_a:
            session.add(VendorAddress(vendor_id=win.id, raw=a.raw, normalized=a.normalized, locality=a.locality,
                                      postal_code=a.postal_code, is_branch=True, source_id=a.source_id))
    have_s = {s.url for s in session.scalars(select(VendorSource).where(VendorSource.vendor_id == win.id))}
    for s in session.scalars(select(VendorSource).where(VendorSource.vendor_id == lose.id)):
        if s.url not in have_s:
            session.add(VendorSource(vendor_id=win.id, url=s.url, source_type=s.source_type,
                                     robots_allowed=s.robots_allowed))
    for model, col in ((VendorCategory, "category_id"), (VendorBrand, "brand_id"), (VendorProduct, "product_id")):
        for row in session.scalars(select(model).where(model.vendor_id == lose.id)):
            cur = session.get(model, (win.id, getattr(row, col)))
            attrs = {k: getattr(row, k) for k in row.__table__.columns.keys() if k not in ("vendor_id",)}
            if cur is None:
                session.add(model(vendor_id=win.id, **attrs))
            elif row.confidence > cur.confidence:
                for k, v in attrs.items():
                    if k != col:
                        setattr(cur, k, v)
    for f in _FILL:
        if getattr(win, f) is None and getattr(lose, f) is not None:
            setattr(win, f, getattr(lose, f))


def resolve(session: Session, candidate_id: int, action: str, reviewer: str,
            winner_id: int | None = None) -> DuplicateCandidate:
    c = session.get(DuplicateCandidate, candidate_id)
    if c is None or c.status != "pending":
        raise ValueError(f"candidate {candidate_id} not found or already resolved")
    if action not in ("merge", "not_duplicate"):
        raise ValueError("action must be 'merge' or 'not_duplicate'")
    a, b = session.get(Vendor, c.vendor_a_id), session.get(Vendor, c.vendor_b_id)
    if action == "merge":
        if a.status != "active" or b.status != "active":
            raise ValueError("both vendors must be active to merge")
        if winner_id is not None:
            if winner_id not in (a.id, b.id):
                raise ValueError("winner must be one of the pair")
            win, lose = (a, b) if winner_id == a.id else (b, a)
        else:
            win, lose = choose_winner(session, a, b)
        _copy_children(session, win, lose)
        lose.status, lose.merged_into_id = "merged", win.id
    c.status = "merged" if action == "merge" else "not_duplicate"
    c.reviewed_by, c.reviewed_at = reviewer, datetime.now(timezone.utc)
    session.flush()
    return c
