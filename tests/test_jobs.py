from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select

from conftest import fixture_text
from test_crawler import html, make_fetcher
from test_repo_export import new_run
from vendor_engine.jobs.queue import claim_next, enqueue_crawl_jobs, run_job
from vendor_engine.settings import settings
from vendor_engine.storage.enrich import apply_enrichment  # noqa: F401
from vendor_engine.storage.models import CrawlJob, Vendor
from vendor_engine.storage.repo import ingest_urls
from vendor_engine.storage.seed import seed_categories


def site_fetcher(page="jsonld_business.html", status=200):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404)
        return html(fixture_text(page)) if status == 200 else httpx.Response(status)
    return make_fetcher(handler)


def setup_vendor(session, domain="synthetic-plywood.example"):
    seed_categories(session)
    ingest_urls(session, [domain], {})
    return session.scalar(select(Vendor).where(Vendor.domain == domain))


def test_enqueue_skips_duplicates_unknown_and_inactive(session):
    a = setup_vendor(session)
    ingest_urls(session, ["b.example"], {})
    b = session.scalar(select(Vendor).where(Vendor.domain == "b.example"))
    b.status = "merged"
    created, skipped = enqueue_crawl_jobs(session, [a.id, b.id, 9999])
    assert [j.vendor_id for j in created] == [a.id]
    assert {(s["vendor_id"], s["reason"]) for s in skipped} == {
        (b.id, "vendor is merged"), (9999, "vendor not found")}
    created2, skipped2 = enqueue_crawl_jobs(session, [a.id])
    assert created2 == [] and skipped2[0]["reason"] == "job already queued or running"


def test_enqueue_by_staleness(session):
    a = setup_vendor(session)
    ingest_urls(session, ["fresh.example"], {})
    fresh = session.scalar(select(Vendor).where(Vendor.domain == "fresh.example"))
    fresh.last_crawled_at = datetime.now(timezone.utc)
    a.last_crawled_at = datetime.now(timezone.utc) - timedelta(days=45)
    created, _ = enqueue_crawl_jobs(session, stale_days=30)
    assert [j.vendor_id for j in created] == [a.id]


def test_claim_is_exclusive_ordered_and_respects_backoff(session):
    a = setup_vendor(session)
    ingest_urls(session, ["b.example"], {})
    b = session.scalar(select(Vendor).where(Vendor.domain == "b.example"))
    enqueue_crawl_jobs(session, [a.id, b.id])
    j1 = claim_next(session)
    assert j1.vendor_id == a.id and j1.state == "running" and j1.attempts == 1
    j2 = claim_next(session)
    assert j2.vendor_id == b.id
    assert claim_next(session) is None  # running jobs are not handed out twice
    j2.state, j2.next_attempt_at = "pending", datetime.now(timezone.utc) + timedelta(minutes=5)
    assert claim_next(session) is None  # backoff not elapsed


def test_crashed_worker_job_is_reclaimed_after_timeout(session):
    a = setup_vendor(session)
    (job,), _ = enqueue_crawl_jobs(session, [a.id])
    claim_next(session)
    assert claim_next(session) is None
    job.started_at = datetime.now(timezone.utc) - timedelta(minutes=settings.job_stale_minutes + 1)
    again = claim_next(session)
    assert again.id == job.id and again.attempts == 2


def test_successful_job_populates_vendor_and_records_result(session):
    a = setup_vendor(session)
    enqueue_crawl_jobs(session, [a.id], max_pages=1, max_depth=0)
    job = claim_next(session)
    fetcher, _ = site_fetcher()
    run_job(session, job, fetcher, new_run(session))
    assert (job.state, job.result_status) == ("done", "ok") and job.finished_at and job.last_error is None
    assert a.canonical_name == "Synthetic Plywood Traders Pvt Ltd" and a.last_crawled_at is not None


def test_transient_failure_retries_with_backoff_then_fails(session, monkeypatch):
    a = setup_vendor(session)
    enqueue_crawl_jobs(session, [a.id])
    run = new_run(session)
    fetcher, _ = site_fetcher(status=503)
    job = claim_next(session)
    run_job(session, job, fetcher, run)
    assert job.state == "pending" and job.attempts == 1 and job.next_attempt_at > datetime.now(timezone.utc)
    job.next_attempt_at = datetime.now(timezone.utc)
    job = claim_next(session)
    run_job(session, job, fetcher, run)
    job.next_attempt_at = datetime.now(timezone.utc)
    job = claim_next(session)
    run_job(session, job, fetcher, run)
    assert job.state == "failed" and job.attempts == settings.job_max_attempts and job.finished_at
    assert "http_error" in job.last_error


def test_permanent_failures_are_not_retried(session):
    a = setup_vendor(session)
    enqueue_crawl_jobs(session, [a.id])
    job = claim_next(session)
    fetcher, _ = site_fetcher(page="js_shell.html")
    run_job(session, job, fetcher, new_run(session))
    assert job.state == "done" and job.result_status == "failed" and job.result_reason == "js_required"
    assert job.attempts == 1


def test_marketplace_site_job_is_done_and_skipped(session):
    a = setup_vendor(session)
    enqueue_crawl_jobs(session, [a.id])
    job = claim_next(session)
    fetcher, _ = site_fetcher(page="indiamart_template.html")
    run_job(session, job, fetcher, new_run(session))
    assert job.state == "done" and job.result_status == "skipped_tos_review" and a.status == "needs_tos_review"


def test_job_for_vendor_removed_meanwhile_is_skipped(session):
    a = setup_vendor(session)
    enqueue_crawl_jobs(session, [a.id])
    job = claim_next(session)
    a.status = "removed"
    fetcher, _ = site_fetcher()
    run_job(session, job, fetcher, new_run(session))
    assert job.state == "done" and job.result_status == "skipped" and a.canonical_name is None
