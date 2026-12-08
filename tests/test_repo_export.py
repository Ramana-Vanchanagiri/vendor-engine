import pandas as pd
from sqlalchemy import select

from conftest import fixture_text
from vendor_engine.crawler.site import PageFetch, SiteResult
from vendor_engine.discovery.blocklist import load_blocklist
from vendor_engine.discovery.csv_import import CsvSource
from vendor_engine.export.exporter import vendors_dataframe, write_export
from vendor_engine.extraction.pipeline import extract_page
from vendor_engine.storage.models import (
    CrawlRun, FieldProvenance, Vendor, VendorAddress, VendorContact,
)
from vendor_engine.storage.repo import ingest_urls, save_site_result
from vendor_engine.summary import build_summary
from conftest import FIXTURES


def make_site(fixture, url="https://synthetic-plywood.example/"):
    return SiteResult(start_url=url, status="ok", pages=[PageFetch(url, "ok", 200, 10)],
                      page_results=[extract_page(fixture_text(fixture), url)])


def new_run(session):
    r = CrawlRun()
    session.add(r)
    session.flush()
    return r.id


def test_ingest_dedupes_blocks_and_rejects_invalid(session):
    urls = list(CsvSource(FIXTURES / "sites_template.csv").urls())
    r = ingest_urls(session, urls, load_blocklist())
    assert r.added == ["synthetic-plywood.example"]
    assert r.duplicates == ["synthetic-plywood.example"]  # www/path variant of same domain
    assert [b[0] for b in r.blocked] == ["https://balajigypsum.com/"]
    assert r.invalid == ["not a url"]  # garbage never becomes a vendor


def test_save_site_result_stores_fields_with_provenance(session):
    ingest_urls(session, ["synthetic-plywood.example"], {})
    v = session.scalar(select(Vendor))
    save_site_result(session, v, make_site("jsonld_business.html"), new_run(session))
    assert v.canonical_name == "Synthetic Plywood Traders Pvt Ltd"
    assert v.name_normalized == "synthetic plywood traders"
    assert v.city == "Hyderabad" and v.postal_code == "500001" and v.latitude == 17.385
    assert v.last_crawled_at is not None
    contacts = {(c.kind, c.value_normalized) for c in session.scalars(select(VendorContact))}
    assert contacts == {("phone", "+919845012367"), ("email", "info@synthetic-plywood.example")}
    prov = session.scalars(select(FieldProvenance).where(FieldProvenance.field_name == "phone")).first()
    assert prov.source_url == "https://synthetic-plywood.example/" and prov.method == "jsonld"
    assert prov.is_verified is False and prov.confidence == 0.9
    assert session.scalar(select(VendorAddress)).normalized.startswith("Plot 1, Test Road")


def test_recrawl_is_idempotent_for_contacts_and_addresses(session):
    ingest_urls(session, ["synthetic-plywood.example"], {})
    v = session.scalar(select(Vendor))
    for _ in range(2):
        save_site_result(session, v, make_site("jsonld_business.html"), new_run(session))
    assert len(session.scalars(select(VendorContact)).all()) == 2
    assert len(session.scalars(select(VendorAddress)).all()) == 1


def test_verified_vendor_is_not_overwritten_by_new_extraction(session):
    ingest_urls(session, ["synthetic-plywood.example"], {})
    v = session.scalar(select(Vendor))
    v.canonical_name, v.city, v.verification_level = "Manually Verified Name", "Secunderabad", "contact_verified"
    session.add(VendorAddress(vendor_id=v.id, raw="Verified Addr", normalized="Verified Addr"))
    session.flush()
    save_site_result(session, v, make_site("jsonld_business.html"), new_run(session))
    assert v.canonical_name == "Manually Verified Name" and v.city == "Secunderabad"
    assert [a.normalized for a in session.scalars(select(VendorAddress))] == ["Verified Addr"]
    assert v.postal_code == "500001"  # empty fields may still be filled; existing ones are never replaced
    assert session.scalars(select(FieldProvenance)).first() is not None  # new claims recorded for review


def test_lower_confidence_does_not_replace_higher_for_unverified(session):
    ingest_urls(session, ["synthetic-plywood.example"], {})
    v = session.scalar(select(Vendor))
    save_site_result(session, v, make_site("jsonld_business.html"), new_run(session))
    save_site_result(session, v, make_site("contact_html_only.html", "https://synthetic-plywood.example/c"),
                     new_run(session))
    assert v.canonical_name == "Synthetic Plywood Traders Pvt Ltd"  # 0.9 JSON-LD beats 0.4 title


def test_marketplace_site_marks_vendor_and_stores_no_content(session):
    ingest_urls(session, ["synthetic-storefront.example"], {})
    v = session.scalar(select(Vendor))
    site = SiteResult(start_url=v.website_url, status="skipped_tos_review", platform="indiamart",
                      reason="hosted on indiamart template", pages=[PageFetch(v.website_url, "skipped_tos")])
    save_site_result(session, v, site, new_run(session))
    assert v.status == "needs_tos_review" and v.canonical_name is None
    assert session.scalars(select(FieldProvenance)).all() == []


def test_export_columns_filters_and_missing_fields(session, tmp_path):
    ingest_urls(session, ["synthetic-plywood.example", "synthetic-laminates.example"], {})
    a, b = session.scalars(select(Vendor).order_by(Vendor.id)).all()
    save_site_result(session, a, make_site("jsonld_business.html"), new_run(session))
    session.flush()
    df = vendors_dataframe(session)
    assert len(df) == 2
    row_a = df[df.vendor_id == a.id].iloc[0]
    assert row_a.phones == "+919845012367" and row_a.name_confidence == 0.9
    assert row_a.data_origin == "Public website data; not independently verified"
    assert row_a.missing_fields == ""
    row_b = df[df.vendor_id == b.id].iloc[0]  # nothing extracted: null, never invented
    assert pd.isna(row_b.business_name) or row_b.business_name is None
    assert "phone" in row_b.missing_fields and "business_name" in row_b.missing_fields
    assert len(vendors_dataframe(session, verification="field_verified")) == 0
    assert len(vendors_dataframe(session, category="plywood")) == 0
    path = write_export(df, tmp_path / "out.csv", "csv")
    assert pd.read_csv(path).shape[0] == 2
    write_export(df, tmp_path / "out.json", "json")
    write_export(df, tmp_path / "out.xlsx", "excel")


def test_summary_counts_ok_failed_and_skipped(session):
    ingest_urls(session, ["good.example", "bad.example", "market.example"], {})
    good, bad, market = session.scalars(select(Vendor).order_by(Vendor.id)).all()
    run = new_run(session)
    save_site_result(session, good, make_site("jsonld_business.html", good.website_url), run)
    save_site_result(session, bad, SiteResult(start_url=bad.website_url, status="failed", reason="timeout",
                                              pages=[PageFetch(bad.website_url, "timeout")]), run)
    save_site_result(session, market, SiteResult(start_url=market.website_url, status="skipped_tos_review",
                                                 pages=[PageFetch(market.website_url, "skipped_tos")]), run)
    s = build_summary(session, run)
    assert s["totals"] == {"ok": 1, "failed": 1, "skipped_tos_review": 1}
    failed = next(v for v in s["vendors"] if v["status"] == "failed")
    assert failed["reason"] == "timeout"
    assert s["completeness"]["phone"] == 1.0
