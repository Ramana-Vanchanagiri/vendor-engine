"""Vendor-submitted information (a permitted discovery source). Requires explicit consent.
Submissions about an EXISTING vendor are stored as provenance for review only: they never change that vendor's
record, so nobody can inject details into someone else's listing."""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.discovery.blocklist import check_blocked
from vendor_engine.normalize.address import normalize_address
from vendor_engine.normalize.email import normalize_email
from vendor_engine.normalize.name import clean_name, normalize_name
from vendor_engine.normalize.phone import normalize_phone
from vendor_engine.normalize.url import get_domain, normalize_url
from vendor_engine.storage.models import (
    FieldProvenance, Vendor, VendorAddress, VendorContact, VendorExtraction, VendorSource,
)

CONF = 0.7  # vendor-provided, not independently verified


class SubmissionError(ValueError):
    pass


def submit_vendor(session: Session, website_url: str, consent: bool, blocklist: dict[str, str],
                  business_name: str | None = None, phone: str | None = None, email: str | None = None,
                  address: str | None = None) -> dict:
    if not consent:
        raise SubmissionError("consent is required: the submitter must agree to the data being listed")
    url = normalize_url(website_url if "://" in website_url else "https://" + website_url)
    if not url:
        raise SubmissionError("invalid website_url")
    phone_n = normalize_phone(phone) if phone else None
    email_n = normalize_email(email) if email else None
    if phone and not phone_n:
        raise SubmissionError("invalid phone number")
    if email and not email_n:
        raise SubmissionError("invalid email")
    domain = get_domain(url)
    reason = check_blocked(domain, blocklist)
    if reason:
        raise SubmissionError(f"domain not accepted: {reason}")
    existing = session.scalar(select(Vendor).where(Vendor.domain == domain))
    if existing is not None and existing.status == "removed":
        raise SubmissionError("this business asked to be removed; contact the operator")

    is_new = existing is None
    if is_new:
        v = Vendor(domain=domain, website_url=url)
        session.add(v)
        session.flush()
        session.add(VendorSource(vendor_id=v.id, url=url, source_type="vendor_submitted"))
    else:
        v = existing
    submitted = {"business_name": business_name and clean_name(business_name), "phone": phone, "email": email,
                 "address": address and normalize_address(address)}
    ext = VendorExtraction(vendor_id=v.id, method="vendor_submission",
                           raw_payload={"consent": True, "submitted_at": datetime.now(timezone.utc).isoformat(),
                                        "applied_to_record": is_new, "fields": {k: x for k, x in submitted.items() if x}})
    session.add(ext)
    session.flush()
    norm = {"business_name": None, "phone": phone_n, "email": email_n, "address": None}
    for name, raw in submitted.items():
        if raw:
            session.add(FieldProvenance(vendor_id=v.id, extraction_id=ext.id, field_name=name, value_raw=raw,
                                        value_normalized=norm[name], method="vendor_submission", source_url=url,
                                        confidence=CONF, is_vendor_provided=True, is_verified=False))
    if is_new:  # only brand-new vendors get the submitted values applied
        if submitted["business_name"]:
            v.canonical_name = submitted["business_name"]
            v.name_normalized = normalize_name(v.canonical_name)
        for kind, raw, n in (("phone", phone, phone_n), ("email", email, email_n)):
            if n:
                session.add(VendorContact(vendor_id=v.id, kind=kind, value_raw=raw, value_normalized=n,
                                          confidence=CONF))
        if submitted["address"]:
            session.add(VendorAddress(vendor_id=v.id, raw=address, normalized=submitted["address"]))
    session.flush()
    return {"vendor_id": v.id, "created": is_new, "applied_to_record": is_new,
            "note": "listed as vendor-submitted, not independently verified" if is_new
            else "vendor already listed; submission recorded for review and not applied"}
