"""REST API for the Rails app. Auth: `X-API-Key` header (keys in API_KEYS). The API refuses to start with no keys."""
import hmac
from typing import Any, Callable, Iterator, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.api import queries
from vendor_engine.dedupe.review import pending_candidates, resolve
from vendor_engine.discovery.blocklist import load_blocklist
from vendor_engine.export.exporter import vendors_dataframe, write_export
from vendor_engine.freshness import build_freshness
from vendor_engine.jobs.queue import enqueue_crawl_jobs
from vendor_engine.settings import settings
from vendor_engine.storage.db import SessionLocal
from vendor_engine.storage.models import Category, CrawlJob, Vendor
from vendor_engine.storage.repo import ingest_urls
from vendor_engine.submissions import SubmissionError, submit_vendor
from vendor_engine.takedown import TakedownError, takedown_vendor
from vendor_engine.verification.workflow import VerificationError, record_verification

Level = Literal["digitally_listed", "contact_verified", "field_verified"]


def get_session() -> Iterator[Session]:
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


# ---------- request models ----------
class IngestIn(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=500)


class SubmissionIn(BaseModel):
    website_url: str
    consent: bool
    business_name: str | None = Field(None, max_length=300)
    phone: str | None = None
    email: str | None = None
    address: str | None = Field(None, max_length=500)


class CrawlJobsIn(BaseModel):
    vendor_ids: list[int] | None = Field(None, max_length=500)
    stale_days: int | None = Field(None, ge=1)
    max_pages: int | None = Field(None, ge=1, le=50)
    max_depth: int | None = Field(None, ge=0, le=3)


class ResolveIn(BaseModel):
    action: Literal["merge", "not_duplicate"]
    reviewer: str = Field(min_length=1)
    winner_id: int | None = None


class VerifyIn(BaseModel):
    level: Level
    verified_by: str = ""
    notes: str = ""
    documents: list[str] = []
    confirmed_fields: list[str] = []
    next_in_days: int | None = Field(None, ge=1)


class TakedownIn(BaseModel):
    reason: str = Field(min_length=3, description="Who asked and when; kept in the tombstone")


def _job(j: CrawlJob) -> dict[str, Any]:
    return {"id": j.id, "vendor_id": j.vendor_id, "state": j.state, "attempts": j.attempts,
            "result_status": j.result_status, "result_reason": j.result_reason, "last_error": j.last_error,
            "created_at": j.created_at, "started_at": j.started_at, "finished_at": j.finished_at,
            "next_attempt_at": j.next_attempt_at}


def create_app(api_keys: list[str] | None = None, session_dep: Callable = get_session) -> FastAPI:
    keys = api_keys if api_keys is not None else settings.api_key_list
    if not keys:
        raise RuntimeError("No API keys configured. Set API_KEYS (comma-separated); the API will not start open.")

    def require_key(x_api_key: str | None = Header(None)) -> None:
        if not x_api_key or not any(hmac.compare_digest(x_api_key, k) for k in keys):
            raise HTTPException(401, "invalid or missing X-API-Key", headers={"WWW-Authenticate": "ApiKey"})

    app = FastAPI(title="Vendor Intelligence Engine API", version="0.4.0",
                  description="Read vendor intelligence, queue crawls, review duplicates, record verifications.")
    auth = [Depends(require_key)]
    Sess = Depends(session_dep)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/categories", dependencies=auth)
    def categories(session: Session = Sess) -> list[dict]:
        rows = session.scalars(select(Category).order_by(Category.id)).all()
        slug = {c.id: c.slug for c in rows}
        return [{"slug": c.slug, "name": c.name, "parent_slug": slug.get(c.parent_id)} for c in rows]

    @app.get("/vendors", dependencies=auth)
    def vendors(session: Session = Sess, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                category: str | None = None, locality: str | None = None, verification: Level | None = None,
                q: str | None = Query(None, description="name/domain contains")) -> dict:
        total, items = queries.list_vendors(session, limit, offset, category, locality, verification, q)
        return {"total": total, "limit": limit, "offset": offset, "items": items}

    @app.get("/vendors/{vendor_id}", dependencies=auth)
    def vendor(vendor_id: int, session: Session = Sess) -> dict:
        v = session.get(Vendor, vendor_id)
        if v is None:
            raise HTTPException(404, "vendor not found")
        if v.status == "removed":
            raise HTTPException(410, "vendor was removed on request")
        return queries.vendor_detail(session, vendor_id)

    @app.get("/vendors/{vendor_id}/provenance", dependencies=auth)
    def vendor_provenance(vendor_id: int, field: str | None = None, session: Session = Sess) -> list[dict]:
        v = session.get(Vendor, vendor_id)
        if v is None:
            raise HTTPException(404, "vendor not found")
        if v.status == "removed":
            raise HTTPException(410, "vendor was removed on request")
        return queries.provenance(session, vendor_id, field)

    @app.post("/ingest", dependencies=auth)
    def ingest(body: IngestIn, session: Session = Sess) -> dict:
        r = ingest_urls(session, body.urls, load_blocklist())
        return {"added": r.added, "duplicates": r.duplicates, "invalid": r.invalid,
                "blocked": [{"url": u, "reason": why} for u, why in r.blocked]}

    @app.post("/submissions", status_code=201, dependencies=auth)
    def submissions(body: SubmissionIn, session: Session = Sess) -> dict:
        try:
            return submit_vendor(session, body.website_url, body.consent, load_blocklist(), body.business_name,
                                 body.phone, body.email, body.address)
        except SubmissionError as e:
            raise HTTPException(422, str(e))

    @app.post("/jobs/crawl", status_code=202, dependencies=auth)
    def queue_crawl(body: CrawlJobsIn, session: Session = Sess) -> dict:
        created, skipped = enqueue_crawl_jobs(session, body.vendor_ids, body.stale_days, body.max_pages, body.max_depth)
        return {"jobs": [_job(j) for j in created], "skipped": skipped}

    @app.get("/jobs", dependencies=auth)
    def jobs(state: Literal["pending", "running", "done", "failed"] | None = None,
             limit: int = Query(50, ge=1, le=200), session: Session = Sess) -> list[dict]:
        q = select(CrawlJob).order_by(CrawlJob.id.desc()).limit(limit)
        if state:
            q = q.where(CrawlJob.state == state)
        return [_job(j) for j in session.scalars(q)]

    @app.get("/jobs/{job_id}", dependencies=auth)
    def job(job_id: int, session: Session = Sess) -> dict:
        j = session.get(CrawlJob, job_id)
        if j is None:
            raise HTTPException(404, "job not found")
        return _job(j)

    @app.get("/duplicates", dependencies=auth)
    def duplicates(session: Session = Sess) -> list[dict]:
        return [{"id": c.id, "vendor_a_id": c.vendor_a_id, "vendor_b_id": c.vendor_b_id, "score": c.score,
                 "signals": c.signals} for c in pending_candidates(session)]

    @app.post("/duplicates/{candidate_id}/resolve", dependencies=auth)
    def duplicates_resolve(candidate_id: int, body: ResolveIn, session: Session = Sess) -> dict:
        try:
            c = resolve(session, candidate_id, body.action, body.reviewer, body.winner_id)
        except ValueError as e:
            raise HTTPException(409, str(e))
        return {"id": c.id, "status": c.status}

    @app.post("/vendors/{vendor_id}/verify", dependencies=auth)
    def verify(vendor_id: int, body: VerifyIn, session: Session = Sess) -> dict:
        try:
            r = record_verification(session, vendor_id, body.level, body.verified_by, body.notes, body.documents,
                                    body.confirmed_fields, body.next_in_days)
        except VerificationError as e:
            raise HTTPException(422, str(e))
        return {"vendor_id": vendor_id, "level": r.verification.level, "confirmed_rows": r.confirmed_rows,
                "next_verification_at": r.verification.next_verification_at}

    @app.post("/vendors/{vendor_id}/takedown", dependencies=auth)
    def takedown(vendor_id: int, body: TakedownIn, session: Session = Sess) -> dict:
        try:
            return {"purged_vendor_ids": takedown_vendor(session, vendor_id, body.reason)}
        except TakedownError as e:
            raise HTTPException(404 if "not found" in str(e) else 409, str(e))

    @app.get("/freshness", dependencies=auth)
    def freshness(fresh_days: int = 30, stale_days: int = 90, session: Session = Sess) -> dict:
        return build_freshness(session, fresh_days, stale_days)

    @app.get("/export", dependencies=auth)
    def export(fmt: Literal["csv", "json", "excel"] = Query("csv", alias="format"), locality: str | None = None,
               verification: Level | None = None, category: str | None = None, session: Session = Sess) -> Response:
        df = vendors_dataframe(session, locality, verification, category)
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            path = write_export(df, pathlib.Path(d) / f"vendors.{'xlsx' if fmt == 'excel' else fmt}", fmt)
            data = path.read_bytes()
        media = {"csv": "text/csv", "json": "application/json",
                 "excel": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}[fmt]
        ext = "xlsx" if fmt == "excel" else fmt
        return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="vendors.{ext}"'})

    return app
