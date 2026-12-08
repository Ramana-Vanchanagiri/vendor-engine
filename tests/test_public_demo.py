"""Public demo app. All vendors here are SYNTHETIC test fixtures."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from test_api import crawled_vendor
from vendor_engine.public.app import _safe_cell, create_app
from vendor_engine.storage.models import Vendor, VendorContact


ANY = {"q": "synthetic"}   # the list route needs at least one filter; every fixture vendor name contains this


@pytest.fixture
def make_client(session):
    def dep():
        yield session

    def make(password=""):
        return TestClient(create_app(session_dep=dep, password=password))
    return make


def test_lists_only_name_phone_address_and_hides_everything_else(session, make_client):
    crawled_vendor(session)
    session.commit()
    r = make_client().get("/api/vendors", params=ANY)
    assert r.status_code == 200
    row = r.json()["results"][0]
    assert set(row) == {"name", "phones", "address", "locality", "categories"}
    assert row["phones"] and row["name"]


def test_low_confidence_phone_is_hidden_and_removed_or_merged_vendors_are_not_listed(session, make_client):
    v = crawled_vendor(session)
    low = VendorContact(vendor_id=v.id, kind="phone", value_raw="x", value_normalized="+914443803333", confidence=0.3)
    session.add(low)
    session.flush()
    c = make_client()
    assert "+914443803333" not in c.get("/api/vendors", params=ANY).json()["results"][0]["phones"]
    v2 = session.scalar(select(Vendor).where(Vendor.id == v.id))
    v2.status = "removed"
    session.flush()
    assert c.get("/api/vendors", params=ANY).json()["results"] == []


def test_filters_and_csv(session, make_client):
    v = crawled_vendor(session)
    v.locality = "Goshamahal"
    session.flush()
    c = make_client()
    assert {"name": "Goshamahal", "count": 1} in c.get("/api/filters").json()["localities"]
    assert len(c.get("/api/vendors", params={"locality": "goshamahal"}).json()["results"]) == 1
    assert c.get("/api/vendors", params={"locality": "Uppal"}).json()["results"] == []
    assert c.get("/api/vendors", params={"q": "zzzz-nothing"}).json()["results"] == []
    csv = c.get("/api/vendors.csv", params={"locality": "Goshamahal"})
    assert csv.headers["content-type"].startswith("text/csv")
    assert csv.text.lstrip("﻿").splitlines()[0] == "Name,Phone,Address,Locality,Category"


def test_csv_cells_cannot_become_spreadsheet_formulas():
    assert _safe_cell("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")"
    assert _safe_cell("+919845012367; +914024615877") == "+919845012367; +914024615877"   # phones stay usable
    assert _safe_cell("+cmd|' /C calc'!A0") == "'+cmd|' /C calc'!A0"
    assert _safe_cell("+1+1") == "'+1+1"                      # a formula that only uses digits and + is still blocked
    assert _safe_cell("Normal") == "Normal"
    assert _safe_cell(None) == ""


def test_password_protects_every_route_when_set(session, make_client):
    c = make_client(password="s3cret")
    assert c.get("/").status_code == 401 and c.get("/api/vendors").status_code == 401
    assert c.get("/api/vendors", auth=("anyone", "wrong")).status_code == 401
    assert c.get("/api/vendors", auth=("anyone", "s3cret")).status_code == 200


def test_no_write_routes_and_no_docs(make_client):
    c = make_client()
    assert c.post("/api/vendors", json={}).status_code in (404, 405)
    assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


def test_search_box_matches_what_a_vendor_supplies_not_just_its_name(session, make_client):
    crawled_vendor(session)   # categorised by the synthetic product page, name contains no category word
    cats = make_client().get("/api/filters").json()["categories"]
    assert cats
    word = cats[0]["name"].split()[0].lower()
    assert make_client().get("/api/vendors", params={"q": word}).json()["results"]
    assert make_client().get("/api/vendors", params={"q": "gypsum-nothing-here"}).json()["results"] == []


def test_category_additions_are_valid():
    from vendor_engine.storage.seed import load_category_config
    slugs = {e["slug"] for e in load_category_config()}
    assert {"flooring", "sanitaryware", "lighting", "doors-windows", "interior-designers", "modular-kitchen"} <= slugs


def test_multiple_areas_and_categories_are_combined_with_or(session, make_client):
    v = crawled_vendor(session)
    v.locality = "Goshamahal"
    session.flush()
    c = make_client()
    two = c.get("/api/vendors", params=[("locality", "Uppal"), ("locality", "Goshamahal")]).json()["results"]
    assert len(two) == 1
    assert c.get("/api/vendors", params=[("locality", "Uppal"), ("locality", "Koti")]).json()["results"] == []
    slug = c.get("/api/filters").json()["categories"][0]["slug"]
    assert len(c.get("/api/vendors", params=[("category", "lighting"), ("category", slug)]).json()["results"]) == 1
    assert "Name,Phone" in c.get("/api/vendors.csv", params=[("locality", "Goshamahal"), ("locality", "Uppal")]).text


def test_incomplete_vendors_are_hidden_from_the_demo(session, make_client):
    from vendor_engine.storage.models import VendorAddress
    v = crawled_vendor(session)
    c = make_client()
    assert len(c.get("/api/vendors", params=ANY).json()["results"]) == 1
    for a in session.scalars(select(VendorAddress).where(VendorAddress.vendor_id == v.id)).all():
        session.delete(a)
    session.flush()
    assert c.get("/api/vendors", params=ANY).json()["results"] == []          # no address -> not shown


def test_nothing_is_shown_or_downloadable_until_a_filter_is_chosen(session, make_client):
    crawled_vendor(session)
    c = make_client()
    r = c.get("/api/vendors").json()
    assert r["results"] == [] and r["needs_filter"] is True      # first visit: empty, never the whole list
    assert c.get("/api/vendors.csv").status_code == 400
    assert c.get("/api/vendors", params={"q": "  "}).json()["results"] == []
    # pressing Search with nothing chosen is an explicit request for everything (still row-capped)
    assert len(c.get("/api/vendors", params={"all": "true"}).json()["results"]) == 1
    assert c.get("/api/vendors.csv", params={"all": "true"}).status_code == 200


def test_filter_options_carry_counts_and_total(session, make_client):
    crawled_vendor(session)
    f = make_client().get("/api/filters").json()
    assert f["total"] == 1 and all(c["count"] >= 1 for c in f["categories"])


def test_brand_name_is_configurable_and_escaped(session, make_client, monkeypatch):
    from vendor_engine.settings import settings
    monkeypatch.setattr(settings, "demo_name", "Acme <b>Pages</b>")
    html = make_client().get("/").text
    assert "Acme &lt;b&gt;Pages&lt;/b&gt;" in html and "<b>Pages</b>" not in html


def test_static_export_has_only_public_fields_and_is_noindex(session, tmp_path):
    from vendor_engine.public.static_site import build_static_site
    crawled_vendor(session)
    r = build_static_site(session, tmp_path / "site")
    assert r["vendors"] == 1
    import json
    d = json.loads((tmp_path / "site" / "data.json").read_text())
    assert set(d["vendors"][0]) == {"name", "phones", "address", "locality", "categories", "category_slugs"}
    assert d["filters"]["total"] == 1
    html = (tmp_path / "site" / "index.html").read_text()
    assert 'name="robots" content="noindex' in html and "STATIC MODE" in html and "__NAME__" not in html
    assert "Disallow: /" in (tmp_path / "site" / "robots.txt").read_text()


def test_database_url_from_hosted_providers_is_normalised():
    from vendor_engine.settings import Settings
    assert Settings(database_url="postgresql://u:p@h/db?sslmode=require").database_url.startswith("postgresql+psycopg://u:p@h/db")
    assert Settings(database_url="postgres://u:p@h/db").database_url.startswith("postgresql+psycopg://")
    assert Settings(database_url="postgresql+psycopg://u:p@h/db").database_url == "postgresql+psycopg://u:p@h/db"


def test_bot_page_is_built_from_the_contact_in_the_user_agent(session, tmp_path, monkeypatch):
    from vendor_engine.public.static_site import build_static_site
    from vendor_engine.settings import settings
    crawled_vendor(session)
    monkeypatch.setattr(settings, "user_agent", "ExampleBot/0.1 (+https://example.test/bot; owner@example.test)")
    build_static_site(session, tmp_path / "with")
    page = (tmp_path / "with" / "bot.html").read_text()
    assert "owner@example.test" in page and "User-agent: ExampleBot" in page and "robots" in page
    assert "Allow: /bot" in (tmp_path / "with" / "robots.txt").read_text()
    monkeypatch.setattr(settings, "user_agent", "ExampleBot/0.1")           # no contact configured -> no bot page
    build_static_site(session, tmp_path / "without")
    assert not (tmp_path / "without" / "bot.html").exists()


def test_fetcher_sends_the_contact_in_a_from_header():
    from vendor_engine.crawler.fetcher import Fetcher
    f = Fetcher("ExampleBot/0.1 (+https://example.test/bot; owner@example.test)")
    assert f.client.headers["From"] == "owner@example.test"
    assert "From" not in Fetcher("ExampleBot/0.1").client.headers
