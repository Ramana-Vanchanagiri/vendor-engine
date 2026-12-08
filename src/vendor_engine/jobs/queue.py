"""DB-backed crawl job queue (no Celery/Redis). Workers claim with FOR UPDATE SKIP LOCKED.
Run ONE worker process: per-domain rate limiting lives in that process's Fetcher."""
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from vendor_engine.crawler.fetcher import Fetcher
from vendor_engine.crawler.site import Renderer, crawl_site
from vendor_engine.settings import settings
from vendor_engine.storage.enrich import apply_enrichment
from vendor_engine.storage.models import CrawlJob, Vendor
from vendor_engine.storage.repo import save_site_result

log = logging.getLogger(__name__)
RETRYABLE_REASONS = {"timeout", "http_error"}   # transient; robots/blocked/js_required are NOT retried


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enqueue_crawl_jobs(session: Session, vendor_ids: list[int] | None = None, stale_days: int | None = None,
                       max_pages: int | None = None, max_depth: int | None = None) -> tuple[list[CrawlJob], list[dict]]:
    """Queue crawl jobs. Returns (created, skipped[{vendor_id, reason}])."""
    q = select(Vendor).order_by(Vendor.id)
    if vendor_ids is not None:
        q = q.where(Vendor.id.in_(vendor_ids))
    else:
        q = q.where(Vendor.status == "active")
        if stale_days is not None:
            q = q.where(or_(Vendor.last_crawled_at.is_(None),
                            Vendor.last_crawled_at < _now() - timedelta(days=stale_days)))
        else:
            q = q.where(Vendor.last_crawled_at.is_(None))
    params = {"max_pages": max_pages or settings.max_pages_per_site, "max_depth": max_depth or settings.max_depth}
    created, skipped = [], []
    found = set()
    for v in session.scalars(q):
        found.add(v.id)
        if v.status != "active":
            skipped.append({"vendor_id": v.id, "reason": f"vendor is {v.status}"})
        elif not v.website_url:
            skipped.append({"vendor_id": v.id, "reason": "no website_url"})
        elif session.scalar(select(CrawlJob.id).where(CrawlJob.vendor_id == v.id,
                                                      CrawlJob.state.in_(("pending", "running")))):
            skipped.append({"vendor_id": v.id, "reason": "job already queued or running"})
        else:
            job = CrawlJob(vendor_id=v.id, params=params)
            session.add(job)
            created.append(job)
    for vid in (vendor_ids or []):
        if vid not in found:
            skipped.append({"vendor_id": vid, "reason": "vendor not found"})
    session.flush()
    return created, skipped


def claim_next(session: Session) -> CrawlJob | None:
    """Atomically claim one due job. Jobs 'running' longer than job_stale_minutes (crashed worker) are reclaimable."""
    now = _now()
    stale = now - timedelta(minutes=settings.job_stale_minutes)
    job = session.scalar(
        select(CrawlJob).where(or_(
            (CrawlJob.state == "pending") & (CrawlJob.next_attempt_at <= now),
            (CrawlJob.state == "running") & (CrawlJob.started_at < stale)))
        .order_by(CrawlJob.id).limit(1).with_for_update(skip_locked=True))
    if job is None:
        return None
    job.state, job.attempts, job.started_at = "running", job.attempts + 1, now
    session.flush()
    return job


def run_job(session: Session, job: CrawlJob, fetcher: Fetcher, run_id: int,
            renderer: Renderer | None = None) -> CrawlJob:
    """Execute a claimed job and record the outcome. Exceptions and transient site failures are retried with
    exponential backoff up to job_max_attempts."""
    vendor = session.get(Vendor, job.vendor_id)
    p = job.params or {}
    try:
        if vendor is None or vendor.status != "active" or not vendor.website_url:
            job.state, job.result_status = "done", "skipped"
            job.result_reason = f"vendor unavailable ({vendor.status if vendor else 'missing'})"
        else:
            site = crawl_site(vendor.website_url, fetcher, max_pages=p.get("max_pages", settings.max_pages_per_site),
                              max_depth=p.get("max_depth", settings.max_depth), renderer=renderer)
            save_site_result(session, vendor, site, run_id)
            apply_enrichment(session, vendor, site)
            job.result_status, job.result_reason = site.status, site.reason
            if site.status == "failed" and site.reason in RETRYABLE_REASONS:
                raise _Transient(site.reason)
            job.state, job.last_error = "done", None
    except Exception as e:  # noqa: BLE001 - one job must never kill the worker
        log.warning("job %s attempt %s failed: %s", job.id, job.attempts, e)
        job.last_error = f"{type(e).__name__}: {e}"[:500]
        if job.attempts >= settings.job_max_attempts:
            job.state = "failed"
        else:
            job.state = "pending"
            job.next_attempt_at = _now() + timedelta(minutes=2 ** job.attempts)
    if job.state in ("done", "failed"):
        job.finished_at = _now()
    session.flush()
    return job


class _Transient(Exception):
    pass
