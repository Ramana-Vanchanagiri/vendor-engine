import io
import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import fixture_text
from test_repo_export import make_site, new_run
from vendor_engine.api.app import create_app
from vendor_engine.crawler.site import PageFetch, SiteResult
from vendor_engine.extraction.pipeline import extract_page
from vendor_engine.storage.enrich import apply_enrichment
from vendor_engine.storage.models import Vendor
from vendor_engine.storage.repo import ingest_urls, save_site_result
from vendor_engine.storage.seed import seed_categories

KEY = {"X-API-Key": "test-key"}


@pytest.fixture
def client(session):
    def dep():
        yield session  # same session as the test; truncated afterwards by the fixture
    return TestClient(create_app(["test-key", "second-key"], session_dep=dep))


def crawled_vendor(session, domain="synthetic-boards.example"):
    """Vendor with contacts from JSON-LD plus categories/brands from the product page."""
    seed_categories(session)
    ingest_urls(session, [domain], {})
    v = session.scalar(select(Vendor).where(Vendor.domain == domain))
    url = f"https://{domain}/products"
    pages = [extract_page(fixture_text("jsonld_business.html"), f"https://{domain}/"),
             extract_page(fixture_text("products_page.html"), url)]
    site = SiteResult(start_url=url, status="ok", pages=[PageFetch(p.url, "ok") for p in pages], page_results=pages)
    save_site_result(session, v, site, new_run(session))
    apply_enrichment(session, v, site)
    return v


# ---------- auth ----------
def test_health_is_public_everything_else_needs_a_key(client):
    assert client.get("/health").json() == {"status": "ok"}
    for path in ("/vendors", "/categories", "/jobs", "/duplicates", "/export", "/freshness", "/vendors/1"):
        assert client.get(path).status_code == 401, path
        assert client.get(path, headers={"X-API-Key": "wrong"}).status_code == 401, path
    assert client.post("/ingest", json={"urls": ["a.example"]}).status_code == 401
    assert client.get("/vendors", headers={"X-API-Key": "second-key"}).status_code == 200


def test_app_refuses_to_start_without_keys():
    with pytest.raises(RuntimeError):
        create_app([])


# ---------- reading ----------
def test_vendor_list_and_detail_expose_claims_with_evidence(client, session):
    v = crawled_vendor(session)
    body = client.get("/vendors", headers=KEY).json()
    assert body["total"] == 1 and body["items"][0]["id"] == v.id
    item = body["items"][0]
    assert item["business_name"] == "Synthetic Plywood Traders Pvt Ltd"
    assert item["phones"][0]["value"] == "+919845012367" and item["data_origin"] == "public_website"
    assert {c["slug"] for c in item["categories"]} >= {"plywood", "laminate"}
    claimed = {b["name"]: b for b in item["brands"]}
    assert claimed["Greenply"]["claim_type"] == "listed_on_product_page" and claimed["Greenply"]["evidence_url"]
    assert claimed["Kitply"]["claim_type"] == "stated_supplier"
    assert "Formica" in item["brands_mentioned_only"] and "Formica" not in claimed  # never shown as supplied
    assert "disclaimer" in item["verification"]
    d = client.get(f"/vendors/{v.id}", headers=KEY).json()
    assert d["sources"] and d["products"] and d["verification_history"] == [] and "plywood" in d["category_evidence"]


def test_provenance_endpoint_answers_where_a_value_came_from(client, session):
    v = crawled_vendor(session)
    rows = client.get(f"/vendors/{v.id}/provenance?field=phone", headers=KEY).json()
    assert rows and all(r["field"] == "phone" for r in rows)
    assert rows[0]["source_url"].startswith("https://synthetic-boards.example") and rows[0]["method"] == "jsonld"
    assert rows[0]["is_vendor_provided"] is True and rows[0]["is_verified"] is False


def test_filters_pagination_and_not_found(client, session):
    crawled_vendor(session)
    ingest_urls(session, ["empty-one.example", "empty-two.example"], {})
    h = KEY
    assert client.get("/vendors?limit=2&offset=0", headers=h).json()["total"] == 3
    assert len(client.get("/vendors?limit=2&offset=2", headers=h).json()["items"]) == 1
    assert client.get("/vendors?category=plywood", headers=h).json()["total"] == 1
    assert client.get("/vendors?category=sheet-materials", headers=h).json()["total"] == 1  # parent includes children
    assert client.get("/vendors?category=glass", headers=h).json()["total"] == 0
    assert client.get("/vendors?q=empty-two", headers=h).json()["total"] == 1
    assert client.get("/vendors?verification=field_verified", headers=h).json()["total"] == 0
    assert client.get("/vendors?verification=bogus", headers=h).status_code == 422
    assert client.get("/vendors?limit=1000", headers=h).status_code == 422
    assert client.get("/vendors/9999", headers=h).status_code == 404
    cats = client.get("/categories", headers=h).json()
    assert {"slug": "plywood", "name": "Plywood Suppliers", "parent_slug": "sheet-materials"} in cats


# ---------- writing ----------
def test_ingest_endpoint_reports_blocked_duplicate_invalid(client):
    r = client.post("/ingest", headers=KEY, json={"urls": ["new.example", "new.example/about", "balajigypsum.com",
                                                           "not a url"]}).json()
    assert r["added"] == ["new.example"] and r["duplicates"] == ["new.example"] and r["invalid"] == ["not a url"]
    assert r["blocked"][0]["url"] == "balajigypsum.com"
    assert client.post("/ingest", headers=KEY, json={"urls": []}).status_code == 422


def test_submission_endpoint(client, session):
    r = client.post("/submissions", headers=KEY, json={"website_url": "sub.example", "consent": True,
                                                       "business_name": "Synthetic Sub Co", "phone": "9845012367"})
    assert r.status_code == 201 and r.json()["created"] is True
    d = client.get(f"/vendors/{r.json()['vendor_id']}", headers=KEY).json()
    assert d["data_origin"] == "vendor_submitted" and d["phones"][0]["value"] == "+919845012367"
    assert client.post("/submissions", headers=KEY, json={"website_url": "x.example", "consent": False}).status_code == 422
    again = client.post("/submissions", headers=KEY, json={"website_url": "sub.example", "consent": True,
                                                           "business_name": "Other Name"}).json()
    assert again["created"] is False and again["applied_to_record"] is False


def test_job_endpoints(client, session):
    v = crawled_vendor(session)
    r = client.post("/jobs/crawl", headers=KEY, json={"vendor_ids": [v.id, 9999], "max_pages": 3})
    assert r.status_code == 202
    jobs = r.json()["jobs"]
    assert len(jobs) == 1 and jobs[0]["state"] == "pending" and r.json()["skipped"][0]["reason"] == "vendor not found"
    jid = jobs[0]["id"]
    assert client.get(f"/jobs/{jid}", headers=KEY).json()["vendor_id"] == v.id
    assert [j["id"] for j in client.get("/jobs?state=pending", headers=KEY).json()] == [jid]
    assert client.get("/jobs?state=done", headers=KEY).json() == []
    assert client.get("/jobs/9999", headers=KEY).status_code == 404
    assert client.post("/jobs/crawl", headers=KEY, json={"max_pages": 500}).status_code == 422
    dup = client.post("/jobs/crawl", headers=KEY, json={"vendor_ids": [v.id]}).json()
    assert dup["jobs"] == [] and dup["skipped"][0]["reason"] == "job already queued or running"


def test_duplicates_and_verification_and_takedown_endpoints(client, session):
    from test_dedupe import add_vendor
    from vendor_engine.dedupe.scan import scan_duplicates
    a = add_vendor(session, "Synthetic Ply Mart", "a.example", ["+911111111111"], city="Hyderabad")
    b = add_vendor(session, "Synthetic Ply Mart", "b.example", ["+911111111111"])
    scan_duplicates(session)
    dups = client.get("/duplicates", headers=KEY).json()
    assert len(dups) == 1 and dups[0]["signals"]["shared_phones"] == ["+911111111111"]
    cid = dups[0]["id"]
    assert client.post(f"/duplicates/{cid}/resolve", headers=KEY,
                       json={"action": "merge", "reviewer": "Asha", "winner_id": 9999}).status_code == 409
    assert client.post(f"/duplicates/{cid}/resolve", headers=KEY, json={"action": "nuke", "reviewer": "x"}).status_code == 422
    ok = client.post(f"/duplicates/{cid}/resolve", headers=KEY, json={"action": "merge", "reviewer": "Asha", "winner_id": a.id})
    assert ok.json() == {"id": cid, "status": "merged"}
    assert client.post(f"/duplicates/{cid}/resolve", headers=KEY,
                       json={"action": "not_duplicate", "reviewer": "Asha"}).status_code == 409  # already resolved

    bad = client.post(f"/vendors/{a.id}/verify", headers=KEY, json={"level": "contact_verified", "verified_by": "Asha"})
    assert bad.status_code == 422  # notes required
    good = client.post(f"/vendors/{a.id}/verify", headers=KEY,
                       json={"level": "contact_verified", "verified_by": "Asha", "notes": "Called, confirmed"})
    assert good.status_code == 200 and good.json()["next_verification_at"]
    d = client.get(f"/vendors/{a.id}", headers=KEY).json()
    assert d["verification"]["verified_by"] == "Asha" and d["data_origin"] == "contact_verified"
    assert d["verification_history"][0]["notes"] == "Called, confirmed"

    assert client.post(f"/vendors/{a.id}/takedown", headers=KEY, json={"reason": "x"}).status_code == 422  # too short
    t = client.post(f"/vendors/{a.id}/takedown", headers=KEY, json={"reason": "owner request 2026-12-06"})
    assert t.status_code == 200 and set(t.json()["purged_vendor_ids"]) == {a.id, b.id}  # merged-in vendor purged too
    assert client.get(f"/vendors/{a.id}", headers=KEY).status_code == 410
    assert client.get(f"/vendors/{a.id}/provenance", headers=KEY).status_code == 410
    assert client.post(f"/vendors/{a.id}/takedown", headers=KEY, json={"reason": "owner request again"}).status_code == 409
    assert client.post("/vendors/9999/takedown", headers=KEY, json={"reason": "owner request"}).status_code == 404
    assert client.get("/vendors", headers=KEY).json()["total"] == 0


def test_export_and_freshness_endpoints(client, session):
    crawled_vendor(session)
    csv = client.get("/export?format=csv", headers=KEY)
    assert csv.headers["content-type"].startswith("text/csv") and "vendors.csv" in csv.headers["content-disposition"]
    df = pd.read_csv(io.StringIO(csv.text), dtype=str)
    assert len(df) == 1 and df.iloc[0].phones == "+919845012367"
    js = client.get("/export?format=json", headers=KEY)
    assert json.loads(js.text)[0]["business_name"] == "Synthetic Plywood Traders Pvt Ltd"
    xl = client.get("/export?format=excel&category=plywood", headers=KEY)
    assert "spreadsheetml" in xl.headers["content-type"] and len(pd.read_excel(io.BytesIO(xl.content))) == 1
    assert len(json.loads(client.get("/export?format=json&category=glass", headers=KEY).text)) == 0
    assert client.get("/export?format=pdf", headers=KEY).status_code == 422
    fr = client.get("/freshness", headers=KEY).json()
    assert fr["counts"]["fresh"] == 1
