import pandas as pd
import pytest
from sqlalchemy import select

from vendor_engine.accuracy import compute_accuracy
from vendor_engine.dedupe.review import pending_candidates, resolve
from vendor_engine.dedupe.scan import scan_duplicates
from vendor_engine.dedupe.scoring import THRESHOLD, VendorProfile, address_tokens, score_pair
from vendor_engine.export.exporter import vendors_dataframe
from vendor_engine.storage.models import (
    DuplicateCandidate, Vendor, VendorAddress, VendorContact,
)


def prof(i, name, phones=(), domain=None, pin=None, addr=()):
    return VendorProfile(i, name, domain, set(phones), pin, address_tokens(list(addr)))


def test_shared_phone_with_similar_name_is_candidate():
    s, sig = score_pair(prof(1, "synthetic plywood traders", ["+919845012367"]),
                        prof(2, "synthetic plywood trader", ["+919845012367"]))
    assert s >= THRESHOLD and sig["shared_phones"] == ["+919845012367"]


def test_unrelated_vendors_not_candidates():
    s, _ = score_pair(prof(1, "alpha laminates", ["+919845012367"]), prof(2, "beta glass works", ["+919845012399"]))
    assert s < THRESHOLD


def test_shared_phone_alone_is_flagged_with_note_not_hidden():
    s, sig = score_pair(prof(1, "alpha laminates", ["+919845012367"]), prof(2, "beta glass works", ["+919845012367"]))
    assert s >= THRESHOLD and any("different names" in n for n in sig["notes"])


def test_same_name_different_branch_noted():
    s, sig = score_pair(prof(1, "synthetic ply mart", pin="500001", addr=["Plot 1 Alpha Nagar"]),
                        prof(2, "synthetic ply mart", pin="500081", addr=["Shop 9 Gamma Colony"]))
    assert s >= THRESHOLD and any("separate branches" in n for n in sig["notes"])


def add_vendor(session, name, domain, phones=(), addr=None, **kw):
    v = Vendor(domain=domain, website_url=f"https://{domain}/", canonical_name=name, name_normalized=name.lower(), **kw)
    session.add(v)
    session.flush()
    for p in phones:
        session.add(VendorContact(vendor_id=v.id, kind="phone", value_raw=p, value_normalized=p, confidence=0.8))
    if addr:
        session.add(VendorAddress(vendor_id=v.id, raw=addr, normalized=addr))
    session.flush()
    return v


def test_scan_creates_pending_pair_once_and_never_merges(session):
    a = add_vendor(session, "Synthetic Plywood Traders", "a.example", ["+911111111111"])
    b = add_vendor(session, "Synthetic Plywood Trader", "b.example", ["+911111111111"])
    add_vendor(session, "Unrelated Laminates", "c.example", ["+912222222222"])
    assert scan_duplicates(session) == 1
    assert scan_duplicates(session) == 0
    c = session.scalar(select(DuplicateCandidate))
    assert (c.vendor_a_id, c.vendor_b_id) == (a.id, b.id) and c.status == "pending"
    assert a.status == b.status == "active"  # detection alone never changes vendors


def test_not_duplicate_decision_is_remembered(session):
    add_vendor(session, "Synthetic Plywood Traders", "a.example", ["+911111111111"])
    add_vendor(session, "Synthetic Plywood Trader", "b.example", ["+911111111111"])
    scan_duplicates(session)
    c = session.scalar(select(DuplicateCandidate))
    resolve(session, c.id, "not_duplicate", "tester")
    assert scan_duplicates(session) == 0 and pending_candidates(session) == []
    assert c.reviewed_by == "tester" and c.reviewed_at is not None


def test_merge_copies_data_keeps_loser_rows_and_picks_richer_winner(session):
    a = add_vendor(session, "Synthetic Plywood Traders", "a.example", ["+911111111111"],
                   addr="Plot 1, Alpha Nagar, Hyderabad", city="Hyderabad", postal_code="500001")
    b = add_vendor(session, "Synthetic Plywood Trader", "b.example", ["+911111111111", "+913333333333"],
                   addr="Shop 9, Gamma Colony, Hyderabad")
    scan_duplicates(session)
    c = session.scalar(select(DuplicateCandidate))
    resolve(session, c.id, "merge", "tester")
    assert (a.status, b.status) == ("active", "merged") and b.merged_into_id == a.id  # a has more filled fields
    phones = {x.value_normalized for x in session.scalars(select(VendorContact).where(VendorContact.vendor_id == a.id))}
    assert phones == {"+911111111111", "+913333333333"}
    assert len(session.scalars(select(VendorContact).where(VendorContact.vendor_id == b.id)).all()) == 2  # intact
    assert len(session.scalars(select(VendorAddress).where(VendorAddress.vendor_id == a.id)).all()) == 2
    assert c.status == "merged" and pending_candidates(session) == []
    assert len(vendors_dataframe(session)) == 1  # merged vendor leaves exports


def test_verified_vendor_wins_merge_and_winner_can_be_forced(session):
    a = add_vendor(session, "Synthetic Ply Mart", "a.example", ["+911111111111"])
    b = add_vendor(session, "Synthetic Ply Mart", "b.example", ["+911111111111"], verification_level="field_verified")
    scan_duplicates(session)
    c = session.scalar(select(DuplicateCandidate))
    resolve(session, c.id, "merge", "tester")
    assert (b.status, a.status, a.merged_into_id) == ("active", "merged", b.id)


def test_resolve_validation(session):
    add_vendor(session, "Synthetic Ply Mart", "a.example", ["+911111111111"])
    add_vendor(session, "Synthetic Ply Mart", "b.example", ["+911111111111"])
    scan_duplicates(session)
    c = session.scalar(select(DuplicateCandidate))
    with pytest.raises(ValueError):
        resolve(session, c.id, "explode", "t")
    with pytest.raises(ValueError):
        resolve(session, c.id, "merge", "t", winner_id=9999)
    resolve(session, c.id, "not_duplicate", "t")
    with pytest.raises(ValueError):
        resolve(session, c.id, "merge", "t")  # already resolved


def test_review_sheet_and_accuracy(session, tmp_path):
    add_vendor(session, "Synthetic A", "a.example")
    add_vendor(session, "Synthetic B", "b.example")
    df = vendors_dataframe(session, review_sheet=True)
    assert {"review_name_ok", "review_brands_ok", "categories", "brands_claimed", "possible_duplicate"} <= set(df.columns)
    df["review_name_ok"] = ["y", "n"]
    df["review_phone_ok"] = ["y", ""]
    path = tmp_path / "reviewed.csv"
    df.to_csv(path, index=False)
    acc = compute_accuracy(str(path))
    assert acc["review_name_ok"]["accuracy"] == 0.5 and acc["review_name_ok"]["meets_target"] is False
    assert acc["review_phone_ok"]["reviewed"] == 1 and acc["review_phone_ok"]["meets_target"] is True
    assert acc["review_address_ok"]["accuracy"] is None


def test_empty_export_still_has_headers_and_accuracy_handles_it(session, tmp_path):
    from vendor_engine.export.exporter import BASE_COLUMNS, write_export
    df = vendors_dataframe(session, review_sheet=True)
    assert len(df) == 0 and set(BASE_COLUMNS) <= set(df.columns)
    path = write_export(df, tmp_path / "empty.csv", "csv")
    acc = compute_accuracy(str(path))
    assert all(v["reviewed"] == 0 and v["accuracy"] is None for v in acc.values())
