import pytest
from sqlalchemy import select

from conftest import fixture_text
from test_repo_export import make_site, new_run
from vendor_engine.dedupe.review import pending_candidates, resolve
from vendor_engine.dedupe.scan import scan_duplicates
from vendor_engine.export.exporter import vendors_dataframe
from vendor_engine.storage.enrich import apply_enrichment
from vendor_engine.storage.models import (
    DuplicateCandidate, FieldProvenance, Vendor, VendorAddress, VendorBrand, VendorContact, VendorExtraction,
    VendorSource, VendorVerification,
)
from vendor_engine.storage.repo import ingest_urls, save_site_result
from vendor_engine.storage.seed import seed_categories
from vendor_engine.submissions import SubmissionError, submit_vendor
from vendor_engine.takedown import TakedownError, takedown_vendor
from vendor_engine.verification.workflow import record_verification


def full_vendor(session, domain="synthetic-plywood.example"):
    seed_categories(session)
    ingest_urls(session, [domain], {})
    v = session.scalar(select(Vendor).where(Vendor.domain == domain))
    site = make_site("jsonld_business.html", f"https://{domain}/")
    save_site_result(session, v, site, new_run(session))
    record_verification(session, v.id, "contact_verified", "Asha", "Owner confirmed name by phone.",
                        confirmed_fields=["business_name"])
    return v


# ---------- takedown ----------
def test_takedown_erases_data_keeps_tombstone_and_blocks_reingest(session):
    v = full_vendor(session)
    assert session.scalars(select(VendorContact)).first() is not None
    takedown_vendor(session, v.id, "Owner email request 2026-12-06")
    for m in (VendorContact, VendorAddress, FieldProvenance, VendorExtraction, VendorVerification, VendorSource):
        assert session.scalars(select(m).where(m.vendor_id == v.id)).all() == [], m.__name__
    assert (v.status, v.canonical_name, v.website_url, v.city, v.latitude) == ("removed", None, None, None, None)
    assert v.removed_at is not None and v.removal_reason.startswith("Owner email") and v.domain
    r = ingest_urls(session, ["https://www.synthetic-plywood.example/"], {})
    assert r.added == [] and r.duplicates == [] and r.blocked[0][1] == "removed on takedown request"
    assert vendors_dataframe(session).empty


def test_takedown_also_purges_vendors_merged_into_it(session):
    seed_categories(session)
    from test_dedupe import add_vendor
    a = add_vendor(session, "Synthetic Ply Mart", "a.example", ["+911111111111"], addr="Plot 1 Alpha Nagar")
    b = add_vendor(session, "Synthetic Ply Mart", "b.example", ["+911111111111", "+913333333333"])
    scan_duplicates(session)
    resolve(session, session.scalar(select(DuplicateCandidate)).id, "merge", "t", winner_id=a.id)
    assert b.status == "merged"
    purged = takedown_vendor(session, a.id, "erasure request")
    assert set(purged) == {a.id, b.id}
    assert session.scalars(select(VendorContact)).all() == []  # merged copy of the data is gone too
    assert b.status == "removed"


def test_takedown_removes_pending_duplicate_pairs_and_validates(session):
    from test_dedupe import add_vendor
    a = add_vendor(session, "Synthetic Ply Mart", "a.example", ["+911111111111"])
    add_vendor(session, "Synthetic Ply Mart", "b.example", ["+911111111111"])
    scan_duplicates(session)
    with pytest.raises(TakedownError):
        takedown_vendor(session, a.id, "  ")
    with pytest.raises(TakedownError):
        takedown_vendor(session, 9999, "x request")
    takedown_vendor(session, a.id, "request")
    assert session.scalars(select(DuplicateCandidate)).all() == [] and pending_candidates(session) == []
    with pytest.raises(TakedownError):
        takedown_vendor(session, a.id, "again")


# ---------- vendor submissions ----------
def test_new_submission_creates_vendor_submitted_listing(session):
    r = submit_vendor(session, "synthetic-new.example", True, {}, business_name="Synthetic New Traders Pvt Ltd",
                      phone="098450 12367", email="Hello@Synthetic-New.example", address="Plot 5, Test Road, Hyderabad")
    v = session.get(Vendor, r["vendor_id"])
    assert r["created"] and v.canonical_name == "Synthetic New Traders Pvt Ltd" and v.verification_level == "digitally_listed"
    assert {(c.kind, c.value_normalized) for c in session.scalars(select(VendorContact))} == {
        ("phone", "+919845012367"), ("email", "hello@synthetic-new.example")}
    assert session.scalar(select(VendorSource)).source_type == "vendor_submitted"
    prov = session.scalars(select(FieldProvenance)).all()
    assert prov and all(p.method == "vendor_submission" and p.is_vendor_provided and not p.is_verified for p in prov)
    ext = session.scalar(select(VendorExtraction))
    assert ext.raw_payload["consent"] is True
    assert vendors_dataframe(session).iloc[0].data_origin == "Vendor-submitted; not independently verified"


def test_submission_for_existing_vendor_never_changes_the_record(session):
    v = full_vendor(session)
    before = (v.canonical_name, {c.value_normalized for c in session.scalars(select(VendorContact))})
    r = submit_vendor(session, "https://synthetic-plywood.example/", True, {}, business_name="Hijacked Name",
                      phone="+91 98765 11111", email="attacker@evil.example")
    assert r["created"] is False and r["applied_to_record"] is False
    assert (v.canonical_name, {c.value_normalized for c in session.scalars(select(VendorContact))}) == before
    assert v.verification_level == "contact_verified"
    rows = session.scalars(select(FieldProvenance).where(FieldProvenance.method == "vendor_submission")).all()
    assert {p.value_raw for p in rows} >= {"Hijacked Name"}  # kept for human review only
    assert session.scalar(select(VendorExtraction).where(VendorExtraction.method == "vendor_submission")
                          ).raw_payload["applied_to_record"] is False


def test_submission_validation(session):
    bad = [dict(website_url="x.example", consent=False), dict(website_url="not a url", consent=True),
           dict(website_url="x.example", consent=True, phone="12345"),
           dict(website_url="x.example", consent=True, email="nope"),
           dict(website_url="balajigypsum.com", consent=True)]
    for kw in bad:
        with pytest.raises(SubmissionError):
            submit_vendor(session, blocklist={"balajigypsum.com": "skip"}, **kw)
    assert session.scalars(select(Vendor)).all() == []
    v = full_vendor(session)
    takedown_vendor(session, v.id, "request")
    with pytest.raises(SubmissionError):
        submit_vendor(session, "synthetic-plywood.example", True, {})
