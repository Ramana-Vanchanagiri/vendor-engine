import logging
from collections import defaultdict
from itertools import combinations

from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.dedupe.scoring import THRESHOLD, VendorProfile, address_tokens, score_pair
from vendor_engine.storage.models import DuplicateCandidate, Vendor, VendorAddress, VendorContact

log = logging.getLogger(__name__)


def load_profiles(session: Session) -> dict[int, VendorProfile]:
    vendors = session.scalars(select(Vendor).where(Vendor.status == "active")).all()
    prof = {v.id: VendorProfile(v.id, v.name_normalized, v.domain, postal_code=v.postal_code) for v in vendors}
    for vid, val in session.execute(select(VendorContact.vendor_id, VendorContact.value_normalized)
                                    .where(VendorContact.kind == "phone")):
        if vid in prof:
            prof[vid].phones.add(val)
    addrs = defaultdict(list)
    for vid, norm in session.execute(select(VendorAddress.vendor_id, VendorAddress.normalized)):
        if vid in prof and norm:
            addrs[vid].append(norm)
    for vid, lst in addrs.items():
        prof[vid].address_tokens = address_tokens(lst)
    return prof


def _blocks(profiles: dict[int, VendorProfile]) -> set[tuple[int, int]]:
    """Candidate pairs: share a phone, a domain, a postal code, or the first name token. Avoids O(n^2) scoring."""
    keyed: dict[tuple, list[int]] = defaultdict(list)
    for p in profiles.values():
        for ph in p.phones:
            keyed[("phone", ph)].append(p.id)
        if p.domain:
            keyed[("domain", p.domain)].append(p.id)
        if p.postal_code:
            keyed[("pin", p.postal_code)].append(p.id)
        if p.name_normalized and len(p.name_normalized.split()[0]) >= 3:
            keyed[("tok", p.name_normalized.split()[0])].append(p.id)
    pairs = set()
    for ids in keyed.values():
        pairs.update(combinations(sorted(set(ids)), 2))
    return pairs


def scan_duplicates(session: Session) -> int:
    """Create 'pending' candidates for new likely-duplicate pairs. Never touches vendor rows."""
    profiles = load_profiles(session)
    existing = {(a, b) for a, b in session.execute(
        select(DuplicateCandidate.vendor_a_id, DuplicateCandidate.vendor_b_id))}
    created = 0
    for a, b in sorted(_blocks(profiles)):
        if (a, b) in existing:  # includes pairs a reviewer already marked not_duplicate
            continue
        score, signals = score_pair(profiles[a], profiles[b])
        if score >= THRESHOLD:
            session.add(DuplicateCandidate(vendor_a_id=a, vendor_b_id=b, score=score, signals=signals))
            created += 1
    session.flush()
    return created
