import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vendor_engine.crawler.site import SiteResult
from vendor_engine.discovery.blocklist import check_blocked
from vendor_engine.extraction.merge import merge_fields
from vendor_engine.normalize.address import normalize_address
from vendor_engine.normalize.name import clean_name, normalize_name
from vendor_engine.normalize.url import get_domain, normalize_url
from vendor_engine.schemas import ExtractedField
from vendor_engine.storage.models import (
    CrawlPage, FieldProvenance, Vendor, VendorAddress, VendorContact, VendorExtraction, VendorSource,
)

log = logging.getLogger(__name__)


@dataclass
class IngestReport:
    added: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    blocked: list[tuple[str, str]] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)


def ingest_urls(session: Session, raw_urls, blocklist: dict[str, str]) -> IngestReport:
    report = IngestReport()
    for raw in raw_urls:
        raw = raw.strip()
        if not raw:
            continue
        url = normalize_url(raw if "://" in raw else "https://" + raw)
        if not url:
            report.invalid.append(raw)
            continue
        domain = get_domain(url)
        reason = check_blocked(domain, blocklist)
        if reason:
            report.blocked.append((raw, reason))
            continue
        existing = session.execute(select(Vendor.id, Vendor.status).where(Vendor.domain == domain)).first()
        if existing:
            if existing.status == "removed":
                report.blocked.append((raw, "removed on takedown request"))
            else:
                report.duplicates.append(domain)
            continue
        v = Vendor(domain=domain, website_url=url)
        v.sources.append(VendorSource(url=url, source_type="official_site"))
        session.add(v)
        session.flush()
        report.added.append(domain)
    return report


def _source(session: Session, vendor: Vendor, url: str) -> VendorSource:
    src = session.scalar(select(VendorSource).where(VendorSource.vendor_id == vendor.id, VendorSource.url == url))
    if src is None:
        src = VendorSource(vendor_id=vendor.id, url=url, source_type="official_site", robots_allowed=True)
        session.add(src)
        session.flush()
    else:
        src.last_collected_at = func.now()
    return src


def save_site_result(session: Session, vendor: Vendor, site: SiteResult, run_id: int) -> None:
    for p in site.pages:
        session.add(CrawlPage(run_id=run_id, vendor_id=vendor.id, url=p.url, status=p.status,
                              http_status=p.http_status, duration_ms=p.duration_ms, error=p.error))
    vendor.last_crawled_at = datetime.now(timezone.utc)
    if site.status == "skipped_tos_review":
        vendor.status = "needs_tos_review"
        return
    if not site.page_results:
        return

    # Best confidence already on record per field, captured BEFORE this run's rows are added.
    prior_best = dict(session.execute(
        select(FieldProvenance.field_name, func.max(FieldProvenance.confidence))
        .where(FieldProvenance.vendor_id == vendor.id).group_by(FieldProvenance.field_name)).all())

    source_ids: dict[str, int] = {}
    for page in site.page_results:
        src = _source(session, vendor, page.url)
        source_ids[page.url] = src.id
        ext = VendorExtraction(vendor_id=vendor.id, source_id=src.id,
                               method="playwright" if page.rendered else "html",
                               raw_payload={"fields": [f.model_dump() for f in page.fields]})
        session.add(ext)
        session.flush()
        for f in page.fields:
            session.add(FieldProvenance(
                vendor_id=vendor.id, extraction_id=ext.id, field_name=f.name, value_raw=f.value_raw,
                value_normalized=f.value_normalized, method=f.method, source_url=f.source_url,
                confidence=f.confidence, is_vendor_provided=True, is_verified=False))

    merged = merge_fields(site.page_results)
    protected = vendor.verification_level != "digitally_listed"

    def may_write(current, f: ExtractedField) -> bool:
        """Overwrite rule: fill empty; replace only unverified data, and only with higher confidence.
        Protected (verified) vendors are never changed here; Phase 2 adds a conflict review queue."""
        if current is None:
            return True
        if protected:
            return False
        return f.confidence > prior_best.get(f.name, 0.0)

    def value(f: ExtractedField) -> str:
        return f.value_normalized or f.value_raw

    s = merged.single
    if "business_name" in s and may_write(vendor.canonical_name, s["business_name"]):
        vendor.canonical_name = clean_name(s["business_name"].value_raw)
        vendor.name_normalized = normalize_name(vendor.canonical_name)
    if "description" in s and may_write(vendor.description, s["description"]):
        vendor.description = s["description"].value_raw
    if "city" in s and may_write(vendor.city, s["city"]):
        vendor.city = s["city"].value_raw
    if "locality" in s and may_write(vendor.locality, s["locality"]):
        vendor.locality = s["locality"].value_raw
    if "postal_code" in s and may_write(vendor.postal_code, s["postal_code"]):
        vendor.postal_code = value(s["postal_code"])
    for attr, key in (("latitude", "latitude"), ("longitude", "longitude")):
        if key in s and may_write(getattr(vendor, attr), s[key]):
            setattr(vendor, attr, float(value(s[key])))
    if "hours" in s and may_write(vendor.hours, s["hours"]):
        vendor.hours = {"raw": s["hours"].value_raw}

    if "address" in s:
        norm = normalize_address(s["address"].value_raw)
        have = {a.lower() for a in session.scalars(
            select(VendorAddress.normalized).where(VendorAddress.vendor_id == vendor.id)) if a}
        if norm.lower() not in have and (not have or not protected):
            session.add(VendorAddress(
                vendor_id=vendor.id, raw=s["address"].value_raw, normalized=norm,
                postal_code=value(s["postal_code"]) if "postal_code" in s else None,
                locality=s["locality"].value_raw if "locality" in s else None,
                source_id=source_ids.get(s["address"].source_url)))

    existing = {(c.kind, c.value_normalized): c for c in session.scalars(
        select(VendorContact).where(VendorContact.vendor_id == vendor.id))}
    for kind, items in (("phone", merged.phones), ("email", merged.emails)):
        for f in items:
            key = (kind, f.value_normalized)
            if key in existing:
                existing[key].confidence = max(existing[key].confidence, f.confidence)
            else:
                session.add(VendorContact(
                    vendor_id=vendor.id, kind=kind, value_raw=f.value_raw, value_normalized=f.value_normalized,
                    confidence=f.confidence, source_id=source_ids.get(f.source_url)))
    session.flush()
