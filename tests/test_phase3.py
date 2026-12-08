from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from conftest import fixture_text
from test_crawler import Clock, html, make_fetcher
from test_repo_export import make_site, new_run
from vendor_engine.crawler.site import crawl_site
from vendor_engine.export.exporter import vendors_dataframe
from vendor_engine.freshness import build_freshness
from vendor_engine.storage.models import FieldProvenance, Vendor, VendorExtraction
from vendor_engine.storage.repo import ingest_urls, save_site_result
from vendor_engine.verification.workflow import (
    VerificationError, due_for_reverification, history, record_verification,
)

URL = "https://shell.example/"


class FakeRenderer:
    def __init__(self, result):
        self.result, self.calls = result, []

    def render(self, url):
        self.calls.append(url)
        return self.result


def shell_fetcher():
    return make_fetcher(lambda r: httpx.Response(404) if r.url.path == "/robots.txt"
                        else html(fixture_text("js_shell.html")))


# ---------- JS rendering fallback ----------
def test_renderer_recovers_js_only_page_and_marks_provenance():
    f, _ = shell_fetcher()
    r = FakeRenderer(fixture_text("jsonld_business.html"))
    site = crawl_site(URL, f, max_depth=0, renderer=r)
    assert r.calls == [URL] and site.status == "ok"
    page = site.page_results[0]
    assert page.rendered is True and site.pages[0].status == "ok"
    assert {fl.method for fl in page.fields if fl.name == "business_name"} >= {"rendered_jsonld"}
    assert all(fl.method.startswith("rendered_") for fl in page.fields)


def test_renderer_not_used_unless_page_needs_it():
    f, _ = make_fetcher(lambda r: httpx.Response(404) if r.url.path == "/robots.txt"
                        else html(fixture_text("jsonld_business.html")))
    r = FakeRenderer("<html>should not be used</html>")
    crawl_site(URL, f, max_depth=0, renderer=r)
    assert r.calls == []


def test_without_renderer_or_when_render_fails_page_stays_js_required():
    f, _ = shell_fetcher()
    assert crawl_site(URL, f, max_depth=0).reason == "js_required"
    f, _ = shell_fetcher()
    site = crawl_site(URL, f, max_depth=0, renderer=FakeRenderer(None))
    assert site.status == "failed" and site.reason == "js_required"


def test_rendered_marketplace_page_is_still_skipped():
    f, _ = shell_fetcher()
    site = crawl_site(URL, f, renderer=FakeRenderer(fixture_text("indiamart_template.html")))
    assert site.status == "skipped_tos_review" and site.page_results == []


def test_rendering_respects_rate_limit():
    f, clock = shell_fetcher()
    crawl_site(URL, f, max_depth=0, renderer=FakeRenderer(fixture_text("jsonld_business.html")))
    assert clock.sleeps  # fetch + render to same domain are spaced by the limiter


def test_rendered_extraction_recorded_as_playwright(session):
    ingest_urls(session, ["shell.example"], {})
    v = session.scalar(select(Vendor))
    site = make_site("jsonld_business.html", URL)
    site.page_results[0].rendered = True
    save_site_result(session, v, site, new_run(session))
    assert session.scalar(select(VendorExtraction)).method == "playwright"


# ---------- verification ----------
def vendor_with_data(session):
    ingest_urls(session, ["synthetic-plywood.example"], {})
    v = session.scalar(select(Vendor))
    save_site_result(session, v, make_site("jsonld_business.html"), new_run(session))
    return v


def test_contact_verification_records_fields_and_marks_provenance(session):
    v = vendor_with_data(session)
    r = record_verification(session, v.id, "contact_verified", "Asha", "Called landline, owner confirmed name",
                            documents=["call-note-1"], confirmed_fields=["business_name", "phone"])
    assert v.verification_level == "contact_verified" and r.confirmed_rows >= 2
    ver = {(p.field_name): p.is_verified for p in session.scalars(select(FieldProvenance))}
    assert ver["business_name"] and ver["phone"]
    assert not ver["email"] and not ver["address"]  # only what was actually confirmed
    assert r.verification.next_verification_at is not None
    assert r.verification.documents == {"files": ["call-note-1"], "confirmed_fields": ["business_name", "phone"]}


def test_verification_is_append_only_and_defaults_by_level(session):
    v = vendor_with_data(session)
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    a = record_verification(session, v.id, "contact_verified", "A", "called", now=t0)
    b = record_verification(session, v.id, "field_verified", "B", "visited shop, saw GST certificate",
                            documents=["gst.pdf"], now=t0)
    assert [h.level for h in history(session, v.id)] == ["contact_verified", "field_verified"]
    assert (a.verification.next_verification_at - t0).days == 180
    assert (b.verification.next_verification_at - t0).days == 365
    assert v.verification_level == "field_verified"


def test_verification_validation(session):
    v = vendor_with_data(session)
    for kwargs in (dict(level="bogus", verified_by="A", notes="x"),
                   dict(level="contact_verified", verified_by="", notes="x"),
                   dict(level="field_verified", verified_by="A", notes="  "),
                   dict(level="contact_verified", verified_by="A", notes="x", confirmed_fields=["description"]),
                   dict(level="digitally_listed", verified_by="A", notes="x", confirmed_fields=["phone"])):
        with pytest.raises(VerificationError):
            record_verification(session, v.id, **kwargs)
    assert v.verification_level == "digitally_listed" and history(session, v.id) == []
    with pytest.raises(VerificationError):
        record_verification(session, 9999, "contact_verified", "A", "x")
    v.status = "merged"
    with pytest.raises(VerificationError):
        record_verification(session, v.id, "contact_verified", "A", "x")


def test_verified_vendor_is_protected_on_next_crawl(session):
    v = vendor_with_data(session)
    v.canonical_name = "Name As Confirmed By Owner"
    record_verification(session, v.id, "contact_verified", "A", "owner confirmed", confirmed_fields=["business_name"])
    save_site_result(session, v, make_site("jsonld_business.html"), new_run(session))
    assert v.canonical_name == "Name As Confirmed By Owner"


def test_due_for_reverification_and_export_columns(session):
    v = vendor_with_data(session)
    t0 = datetime.now(timezone.utc) - timedelta(days=200)
    record_verification(session, v.id, "contact_verified", "Asha", "called", now=t0)
    assert [x.id for x, _ in due_for_reverification(session)] == [v.id]  # 180-day window has passed
    row = vendors_dataframe(session).iloc[0]
    assert row.verification_level == "contact_verified" and row.verified_by == "Asha"
    assert row.data_origin == "contact_verified" and row.days_since_crawl == 0
    assert row.next_verification_at is not None
    record_verification(session, v.id, "contact_verified", "Asha", "re-called")
    assert due_for_reverification(session) == []


def test_digitally_listed_has_no_verified_by_in_export(session):
    vendor_with_data(session)
    row = vendors_dataframe(session).iloc[0]
    assert row.verified_by is None and row.data_origin.startswith("Public website data")


# ---------- freshness ----------
def test_freshness_buckets(session):
    ingest_urls(session, ["a.example", "b.example", "c.example", "d.example"], {})
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    a, b, c, d = session.scalars(select(Vendor).order_by(Vendor.id)).all()
    a.last_crawled_at = now - timedelta(days=5)
    b.last_crawled_at = now - timedelta(days=60)
    c.last_crawled_at = now - timedelta(days=120)
    r = build_freshness(session, 30, 90, now)
    assert r["counts"] == {"fresh": 1, "aging": 1, "stale": 1, "never": 1}
    assert r["domains"]["stale"] == ["c.example"] and r["domains"]["never"] == ["d.example"]
