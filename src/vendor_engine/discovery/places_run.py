"""Daily Places discovery run: (1) ID-only searches -> new place_ids, (2) website lookups for NEW places only,
within hard budgets, (3) hand websites to the normal ingest path (blocklist, dedupe), (4) queue crawl jobs.
Stored from Google: place_id only. The website becomes the vendor's own website_url; everything else about the
vendor must come from crawling its site."""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vendor_engine.discovery.places_budget import SKU_DETAILS, SKU_SEARCH, PlacesBudget
from vendor_engine.discovery.places_client import (
    PlacesAuthError, PlacesClient, PlacesError, PlacesNotFound, PlacesRateLimited,
)
from vendor_engine.jobs.queue import enqueue_crawl_jobs
from vendor_engine.storage.models import PlaceCandidate, PlacesQuery, Vendor, VendorSource
from vendor_engine.storage.repo import ingest_urls
from vendor_engine.normalize.url import get_domain, normalize_url

log = logging.getLogger(__name__)
MAX_CONSECUTIVE_ERRORS = 3


@dataclass
class RunReport:
    queries_run: int = 0
    search_calls: int = 0
    new_places: int = 0
    details_calls: int = 0
    ingested: int = 0
    duplicate: int = 0
    blocked: int = 0
    no_website: int = 0
    gone: int = 0
    jobs_queued: int = 0
    stopped_reason: str | None = None     # budget | backlog_full | auth_error | rate_limited | repeated_errors
    vendor_ids: list[int] = field(default_factory=list)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _search_phase(session: Session, client: PlacesClient, budget: PlacesBudget, queries: list[str],
                  max_pages: int, backlog_max: int, rep: RunReport) -> None:
    backlog = session.scalar(select(func.count()).select_from(PlaceCandidate).where(PlaceCandidate.status == "new"))
    if backlog >= backlog_max:
        rep.stopped_reason = rep.stopped_reason or "backlog_full"
        return
    errors = 0
    for q in queries:
        found, new, token = 0, 0, None
        try:
            for _page in range(max_pages):
                if not budget.spend(SKU_SEARCH):
                    rep.stopped_reason = rep.stopped_reason or "budget"
                    return
                rep.search_calls += 1
                ids, token = client.search_ids(q, page_token=token)
                errors = 0
                found += len(ids)
                for pid in ids:
                    cand = session.scalar(select(PlaceCandidate).where(PlaceCandidate.place_id == pid))
                    if cand is None:
                        session.add(PlaceCandidate(place_id=pid, found_by_query=q))
                        new += 1
                    else:
                        cand.last_seen_at = _now()
                session.commit()
                if not token:
                    break
        except PlacesAuthError:
            rep.stopped_reason = "auth_error"
            return
        except PlacesRateLimited:
            rep.stopped_reason = "rate_limited"
            return
        except PlacesError as e:
            errors += 1
            log.warning("places search failed for %r: %s", q, e)
            if errors >= MAX_CONSECUTIVE_ERRORS:
                rep.stopped_reason = "repeated_errors"
                return
            continue
        pq = session.scalar(select(PlacesQuery).where(PlacesQuery.query == q)) or PlacesQuery(query=q, runs=0)
        pq.runs, pq.last_run_at, pq.last_results, pq.last_new = (pq.runs or 0) + 1, _now(), found, new
        session.add(pq)
        rep.queries_run += 1
        rep.new_places += new
        session.commit()
        backlog += new
        if backlog >= backlog_max:
            rep.stopped_reason = rep.stopped_reason or "backlog_full"
            return


def _resolve_phase(session: Session, client: PlacesClient, budget: PlacesBudget, blocklist: dict[str, str],
                   rep: RunReport) -> None:
    errors = 0
    pending = session.scalars(select(PlaceCandidate).where(PlaceCandidate.status == "new")
                              .order_by(PlaceCandidate.first_seen_at, PlaceCandidate.id)).all()
    for cand in pending:
        if not budget.spend(SKU_DETAILS):
            rep.stopped_reason = rep.stopped_reason or "budget"
            return
        rep.details_calls += 1
        try:
            website = client.website_for(cand.place_id)
            errors = 0
        except PlacesNotFound:
            cand.status, cand.reason, cand.resolved_at = "gone", "place no longer exists", _now()
            rep.gone += 1
            session.commit()
            continue
        except PlacesAuthError:
            rep.stopped_reason = "auth_error"
            return
        except PlacesRateLimited:
            rep.stopped_reason = "rate_limited"
            return
        except PlacesError as e:
            errors += 1
            log.warning("places details failed for %s: %s", cand.place_id, e)  # candidate stays 'new' for tomorrow
            if errors >= MAX_CONSECUTIVE_ERRORS:
                rep.stopped_reason = "repeated_errors"
                return
            continue

        cand.resolved_at = _now()
        url = normalize_url(website if website and "://" in website else f"https://{website}") if website else None
        if not url:
            cand.status, cand.reason = "no_website", "no website listed" if not website else "unusable website value"
            rep.no_website += 1
        else:
            r = ingest_urls(session, [url], blocklist)
            domain = get_domain(url)
            if r.added:
                v = session.scalar(select(Vendor).where(Vendor.domain == domain))
                for src in session.scalars(select(VendorSource).where(VendorSource.vendor_id == v.id)):
                    src.source_type = "api"       # discovered via an API, not typed in by hand
                cand.status, cand.vendor_id = "ingested", v.id
                rep.ingested += 1
                rep.vendor_ids.append(v.id)
            elif r.duplicates:
                cand.status, cand.reason = "duplicate", "website already in database"
                cand.vendor_id = session.scalar(select(Vendor.id).where(Vendor.domain == domain))
                rep.duplicate += 1
            elif r.blocked:
                cand.status, cand.reason = "blocked", r.blocked[0][1]   # reason only; the blocked URL is not kept
                rep.blocked += 1
            else:
                cand.status, cand.reason = "no_website", "unusable website value"
                rep.no_website += 1
        session.commit()


def run_discovery(session: Session, client: PlacesClient, budget: PlacesBudget, queries: list[str],
                  blocklist: dict[str, str], max_pages: int = 1, backlog_max: int = 200,
                  enqueue: bool = True) -> RunReport:
    rep = RunReport()
    _search_phase(session, client, budget, queries, max_pages, backlog_max, rep)
    if rep.stopped_reason not in ("auth_error", "rate_limited", "repeated_errors"):
        _resolve_phase(session, client, budget, blocklist, rep)
    if enqueue and rep.vendor_ids:
        created, _skipped = enqueue_crawl_jobs(session, rep.vendor_ids)
        rep.jobs_queued = len(created)
        session.commit()
    return rep
