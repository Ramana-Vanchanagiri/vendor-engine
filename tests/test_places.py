"""Google Places integration, tested against SIMULATED Google responses (synthetic place IDs, fake key).
Nothing here talks to Google. A real-key smoke test is still needed once a key exists."""
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from vendor_engine.discovery.blocklist import check_blocked, load_blocklist
from vendor_engine.discovery.places_budget import PROVIDER, SKU_DETAILS, SKU_SEARCH, PlacesBudget
from vendor_engine.discovery.places_client import (
    DETAILS_MASK, SEARCH_MASK, PlacesAuthError, PlacesClient, PlacesError, PlacesNotFound, PlacesRateLimited,
)
from vendor_engine.discovery.places_planner import load_plan, next_queries
from vendor_engine.discovery.places_run import run_discovery
from vendor_engine.storage.models import (
    ApiUsage, CrawlJob, FieldProvenance, PlaceCandidate, PlacesQuery, Vendor, VendorAddress, VendorContact,
    VendorSource,
)
from vendor_engine.storage.repo import ingest_urls
from vendor_engine.takedown import takedown_vendor

KEY = "SYNTHETIC-KEY-DO-NOT-LEAK"
TODAY = date(2026, 12, 10)
BL = load_blocklist()


def pid(n: int) -> str:
    return f"SYNTHETIC_PLACE_{n:04d}"


class FakeGoogle:
    """Simulates the two endpoints. `search`: query -> list of pages (each a list of place ids)."""

    def __init__(self, search=None, websites=None, details_status=None, search_status=None):
        self.search, self.websites = search or {}, websites or {}
        self.details_status, self.search_status = details_status or {}, search_status
        self.calls: list[httpx.Request] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        if req.url.path.endswith(":searchText"):
            if self.search_status:
                return httpx.Response(self.search_status)
            body = json.loads(req.content)
            pages = self.search.get(body["textQuery"], [[]])
            idx = int(body["pageToken"][3:]) if body.get("pageToken") else 0
            # extra fields Google might return; we must ignore them
            resp = {"places": [{"id": i, "displayName": {"text": "Synthetic Shop Name"}} for i in pages[idx]]}
            if idx + 1 < len(pages):
                resp["nextPageToken"] = f"tok{idx + 1}"
            return httpx.Response(200, json=resp)
        place_id = req.url.path.rsplit("/", 1)[-1]
        status = self.details_status.get(place_id)
        if status is not None:
            return httpx.Response(status) if status != "net" else (_ for _ in ()).throw(httpx.ConnectError("boom"))
        w = self.websites.get(place_id)
        resp = {"displayName": {"text": "Synthetic Shop Name"}, "nationalPhoneNumber": "+91 99999 00000"}
        if w:
            resp["websiteUri"] = w
        return httpx.Response(200, json=resp)

    def client(self) -> PlacesClient:
        return PlacesClient(KEY, transport=httpx.MockTransport(self.handler))

    def n(self, kind: str) -> int:
        return sum((":searchText" in str(c.url)) == (kind == "search") for c in self.calls)


def budget(session, search=40, details=30, monthly=900, today=TODAY):
    return PlacesBudget(session, search, details, monthly, today=today)


def run(session, g, queries=("q",), max_pages=1, backlog_max=200, enqueue=True, **bk):
    return run_discovery(session, g.client(), budget(session, **bk), list(queries), BL, max_pages, backlog_max, enqueue)


# ---------- client: request shapes, key handling, errors ----------
def test_request_shapes_use_narrowest_field_masks_and_keep_key_out_of_url():
    g = FakeGoogle(search={"q": [[pid(1)]]}, websites={pid(1): "https://a.example/"})
    c = g.client()
    ids, _ = c.search_ids("q")
    assert c.website_for(ids[0]) == "https://a.example/"
    s, d = g.calls
    assert s.method == "POST" and s.url.path == "/v1/places:searchText"
    assert s.headers["x-goog-fieldmask"] == SEARCH_MASK == "places.id,nextPageToken"   # IDs-only SKU
    assert json.loads(s.content) == {"textQuery": "q", "pageSize": 20, "regionCode": "IN"}
    assert d.method == "GET" and d.url.path == f"/v1/places/{pid(1)}" and not d.url.query
    assert d.headers["x-goog-fieldmask"] == DETAILS_MASK == "websiteUri"               # website only
    for r in (s, d):
        assert r.headers["x-goog-api-key"] == KEY and KEY not in str(r.url)


def test_malformed_place_ids_never_reach_a_url():
    g = FakeGoogle()
    c = g.client()
    for bad in ("../../evil", "a/b", "short", "x" * 400, "has space in it", ""):
        with pytest.raises(PlacesError):
            c.website_for(bad)
    assert g.calls == []
    g2 = FakeGoogle(search={"q": [[pid(1), "../evil", "x"]]})
    assert g2.client().search_ids("q")[0] == [pid(1)]  # poisoned ids from a response are dropped


@pytest.mark.parametrize("status,exc", [(401, PlacesAuthError), (403, PlacesAuthError), (429, PlacesRateLimited),
                                        (404, PlacesNotFound), (500, PlacesError), (503, PlacesError)])
def test_http_errors_map_to_exceptions_without_leaking_the_key(status, exc):
    c = FakeGoogle(details_status={pid(1): status}).client()
    with pytest.raises(exc) as e:
        c.website_for(pid(1))
    assert KEY not in str(e.value) and KEY not in repr(e.value)


def test_network_and_garbage_errors_do_not_leak_the_key():
    with pytest.raises(PlacesError) as e:
        FakeGoogle(details_status={pid(1): "net"}).client().website_for(pid(1))
    assert KEY not in str(e.value) and e.value.__cause__ is None  # request details suppressed
    c = PlacesClient(KEY, transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>not json")))
    with pytest.raises(PlacesError):
        c.website_for(pid(1))
    with pytest.raises(PlacesAuthError):
        PlacesClient("")


# ---------- search phase ----------
def test_pagination_follows_token_only_up_to_max_pages(session):
    g = FakeGoogle(search={"q": [[pid(1), pid(2)], [pid(3)]]})
    rep = run(session, g, max_pages=3, details=0)
    assert g.n("search") == 2 and rep.new_places == 3 and rep.queries_run == 1
    session.rollback()
    g1 = FakeGoogle(search={"q2": [[pid(4)], [pid(5)]]})
    run(session, g1, ["q2"], max_pages=1, details=0)
    assert g1.n("search") == 1


def test_query_log_records_results_and_runs(session):
    g = FakeGoogle(search={"q": [[pid(1), pid(2)]]})
    run(session, g, details=0)
    run(session, g, details=0)
    pq = session.scalar(select(PlacesQuery))
    assert (pq.query, pq.runs, pq.last_results, pq.last_new) == ("q", 2, 2, 0)


def test_known_places_are_not_looked_up_again(session):
    g = FakeGoogle(search={"q": [[pid(1), pid(2)]]}, websites={pid(1): "https://one.example/", pid(2): "https://two.example/"})
    run(session, g)
    assert g.n("details") == 2
    before = session.scalar(select(PlaceCandidate.last_seen_at).where(PlaceCandidate.place_id == pid(1)))
    g.calls.clear()
    g.search["q"] = [[pid(1), pid(2), pid(3)]]
    g.websites[pid(3)] = "https://three.example/"
    rep = run(session, g)
    assert g.n("details") == 1 and rep.new_places == 1 and rep.ingested == 1   # only the new place costs a lookup
    assert session.scalar(select(PlaceCandidate.last_seen_at).where(PlaceCandidate.place_id == pid(1))) >= before


def test_backlog_full_skips_search_but_still_resolves(session):
    for i in (1, 2):
        session.add(PlaceCandidate(place_id=pid(i)))
    session.commit()
    g = FakeGoogle(search={"q": [[pid(9)]]}, websites={pid(1): "https://one.example/"})
    rep = run(session, g, backlog_max=2)
    assert g.n("search") == 0 and rep.stopped_reason == "backlog_full" and g.n("details") == 2


# ---------- budgets ----------
def test_daily_details_budget_is_a_hard_stop_and_resumes_tomorrow(session):
    ids = [pid(i) for i in range(1, 6)]
    g = FakeGoogle(search={"q": [ids]}, websites={i: f"https://v{n}.example/" for n, i in enumerate(ids)})
    rep = run(session, g, details=3)
    assert g.n("details") == 3 and rep.ingested == 3 and rep.stopped_reason == "budget"
    assert session.scalar(select(ApiUsage.count).where(ApiUsage.sku == SKU_DETAILS)) == 3
    assert len(session.scalars(select(PlaceCandidate).where(PlaceCandidate.status == "new")).all()) == 2
    g.calls.clear()
    rep2 = run(session, g, queries=[], details=3, today=TODAY + timedelta(days=1))
    assert g.n("details") == 2 and rep2.ingested == 2 and rep2.stopped_reason is None


def test_monthly_budget_counts_earlier_days_and_resets_next_month(session):
    session.add(ApiUsage(provider=PROVIDER, sku=SKU_DETAILS, day=date(2026, 12, 3), count=899))
    session.commit()
    ids = [pid(1), pid(2), pid(3)]
    g = FakeGoogle(search={"q": [ids]}, websites={i: f"https://m{n}.example/" for n, i in enumerate(ids)})
    run(session, g, details=30, monthly=900)
    assert g.n("details") == 1                                    # 899 + 1 = the monthly cap
    g.calls.clear()
    run(session, g, queries=[], details=30, monthly=900, today=date(2027, 1, 2))
    assert g.n("details") == 2                                    # new month, counter starts again


def test_search_budget_stops_the_search_phase(session):
    g = FakeGoogle(search={f"q{i}": [[pid(i)]] for i in range(1, 6)})
    rep = run(session, g, [f"q{i}" for i in range(1, 6)], search=2, details=0)
    assert g.n("search") == 2 and rep.queries_run == 2 and rep.stopped_reason == "budget"


def test_budget_is_persisted_before_the_call_so_a_crash_cannot_undercount(session):
    g = FakeGoogle(search={"q": [[pid(1)]]})

    def crash(req):
        raise RuntimeError("process died mid-call")
    c = PlacesClient(KEY, transport=httpx.MockTransport(crash))
    with pytest.raises(RuntimeError):
        run_discovery(session, c, budget(session), ["q"], BL)
    session.rollback()
    assert session.scalar(select(ApiUsage.count).where(ApiUsage.sku == SKU_SEARCH)) == 1


# ---------- outcomes ----------
def test_resolve_outcomes_and_no_google_content_is_stored(session):
    ingest_urls(session, ["existing.example"], {})
    ingest_urls(session, ["gone-vendor.example"], {})
    takedown_vendor(session, session.scalar(select(Vendor.id).where(Vendor.domain == "gone-vendor.example")), "owner request")
    ids = {n: pid(n) for n in range(1, 10)}
    sites = {1: "https://www.synthetic-vendor.example/about", 2: None, 3: "https://www.justdial.com/Hyderabad/x",
             4: "https://www.facebook.com/syntheticshop", 5: "https://existing.example/", 6: "not a url ???",
             7: "https://gone-vendor.example/", 8: "synthetic-bare.example", 9: "https://abc.business.site/"}
    g = FakeGoogle(search={"q": [list(ids.values())]}, websites={ids[n]: w for n, w in sites.items()},
                   details_status={pid(10): 404})
    g.search["q"][0].append(pid(10))
    rep = run(session, g)
    st = {c.place_id: c for c in session.scalars(select(PlaceCandidate))}
    assert st[ids[1]].status == "ingested" and st[ids[8]].status == "ingested"
    assert st[ids[2]].status == "no_website"
    assert [st[ids[n]].status for n in (3, 4, 9)] == ["blocked"] * 3
    assert st[ids[5]].status == "duplicate" and st[ids[5]].vendor_id == session.scalar(
        select(Vendor.id).where(Vendor.domain == "existing.example"))
    assert st[ids[6]].status == "no_website" and st[pid(10)].status == "gone"
    assert st[ids[7]].status == "blocked" and "takedown" in st[ids[7]].reason
    assert st[ids[3]].reason == "Directory; terms restrict scraping"
    assert all("http" not in (st[ids[n]].reason or "") for n in (3, 4, 9))   # blocked URLs are not kept
    assert (rep.ingested, rep.blocked, rep.no_website, rep.duplicate, rep.gone) == (2, 4, 2, 1, 1)
    # the new vendor: website from Places, source marked as API, and NOTHING else from Google
    v = session.scalar(select(Vendor).where(Vendor.domain == "synthetic-vendor.example"))
    assert v.website_url == "https://www.synthetic-vendor.example/about" and v.canonical_name is None
    assert {s.source_type for s in session.scalars(select(VendorSource).where(VendorSource.vendor_id == v.id))} == {"api"}
    for model, cols in ((Vendor, ("canonical_name", "description", "city", "locality", "postal_code")),
                        (VendorContact, ("value_raw",)), (VendorAddress, ("raw",)), (FieldProvenance, ("value_raw",))):
        for row in session.scalars(select(model)):
            for col in cols:
                val = str(getattr(row, col) or "")
                assert "Synthetic Shop Name" not in val and "99999" not in val


def test_only_place_id_and_bookkeeping_columns_exist_for_google_data():
    """Guard: if someone adds name/address/phone/rating columns for Places data this fails and forces a rethink."""
    assert {c.name for c in PlaceCandidate.__table__.columns} == {
        "id", "place_id", "status", "reason", "vendor_id", "found_by_query", "first_seen_at", "last_seen_at", "resolved_at"}
    from vendor_engine.storage.models import Base
    holders = [t.name for t in Base.metadata.sorted_tables if "place_id" in t.columns]
    assert holders == ["place_candidates"]


def test_crawl_jobs_are_queued_for_new_vendors_only(session):
    ingest_urls(session, ["existing.example"], {})
    g = FakeGoogle(search={"q": [[pid(1), pid(2)]]}, websites={pid(1): "https://fresh.example/", pid(2): "https://existing.example/"})
    rep = run(session, g)
    jobs = session.scalars(select(CrawlJob)).all()
    fresh = session.scalar(select(Vendor.id).where(Vendor.domain == "fresh.example"))
    assert rep.jobs_queued == 1 and [j.vendor_id for j in jobs] == [fresh] and jobs[0].state == "pending"
    session.rollback()
    g2 = FakeGoogle(search={"q9": [[pid(7)]]}, websites={pid(7): "https://fresh2.example/"})
    assert run(session, g2, ["q9"], enqueue=False).jobs_queued == 0


# ---------- failure handling ----------
def test_auth_error_stops_everything_immediately(session):
    g = FakeGoogle(search={"q": [[pid(1), pid(2)]]}, websites={}, details_status={pid(1): 403, pid(2): 403})
    rep = run(session, g)
    assert rep.stopped_reason == "auth_error" and g.n("details") == 1   # no hammering a rejected key
    assert {c.status for c in session.scalars(select(PlaceCandidate))} == {"new"}
    session.rollback()
    g2 = FakeGoogle(search_status=403)
    rep2 = run(session, g2, ["q"])
    assert rep2.stopped_reason == "auth_error" and g2.n("details") == 0 and g2.n("search") == 1


def test_rate_limit_stops_and_leaves_candidates_for_tomorrow(session):
    g = FakeGoogle(search={"q": [[pid(1), pid(2)]]}, details_status={pid(1): 429})
    rep = run(session, g)
    assert rep.stopped_reason == "rate_limited" and g.n("details") == 1
    assert {c.status for c in session.scalars(select(PlaceCandidate))} == {"new"}


def test_transient_errors_skip_one_but_repeated_errors_stop(session):
    ids = [pid(i) for i in range(1, 7)]
    g = FakeGoogle(search={"q": [ids]}, websites={ids[1]: "https://ok.example/"},
                   details_status={ids[0]: 500, ids[2]: 500, ids[3]: 500, ids[4]: 500, ids[5]: 500})
    rep = run(session, g)
    # sequence: 1 fails, 2 succeeds (streak resets), 3/4/5 fail -> third consecutive failure stops the run
    assert rep.ingested == 1 and rep.stopped_reason == "repeated_errors"
    assert g.n("details") == 5                                            # place 6 was never attempted
    statuses = {c.place_id: c.status for c in session.scalars(select(PlaceCandidate))}
    assert statuses[ids[1]] == "ingested"
    assert [statuses[i] for i in (ids[0], ids[2], ids[3], ids[4], ids[5])] == ["new"] * 5   # retried tomorrow


# ---------- planner and config ----------
def test_full_plan_goes_area_by_area_with_priority_areas_first():
    queries, rerun = load_plan()
    n_terms = len({q.split(" in ")[0] for q in queries})
    first_area = {q.split(" in ")[1] for q in queries[:n_terms]}
    assert first_area == {"Begum Bazar, Hyderabad"}                      # all terms in one area first
    assert queries[0].startswith("plywood shop in") and queries[n_terms].endswith("Goshamahal, Hyderabad")
    assert rerun == 30 and len(queries) == len(set(queries)) and all(q.endswith(", Hyderabad") for q in queries)


def test_planner_prefers_never_run_then_oldest_and_respects_window(session):
    plan = ["a", "b", "c", "d", "e"]
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    session.add_all([PlacesQuery(query="a", last_run_at=now - timedelta(days=2)),     # recent: skip
                     PlacesQuery(query="b", last_run_at=now - timedelta(days=40)),    # stale, older
                     PlacesQuery(query="c", last_run_at=now - timedelta(days=31))])   # stale, newer
    session.commit()
    assert next_queries(session, 10, plan, 30, now) == ["d", "e", "b", "c"]
    assert next_queries(session, 2, plan, 30, now) == ["d", "e"]


def test_social_and_google_hosted_domains_are_blocked():
    for d in ("facebook.com", "m.facebook.com", "instagram.com", "linkedin.com", "x.com", "twitter.com",
              "youtube.com", "wa.me", "abc.business.site", "share.google", "justdial.com"):
        assert check_blocked(d, BL), d
    assert check_blocked("synthetic-vendor.example", BL) is None
