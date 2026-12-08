import logging
import contextlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import typer
from sqlalchemy import or_, select

from vendor_engine.log import setup_logging
from vendor_engine.settings import settings

app = typer.Typer(help="Vendor intelligence data engine", no_args_is_help=True)
log = logging.getLogger("vendor_engine.cli")


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    setup_logging(logging.DEBUG if verbose else logging.INFO)


@app.command("version")
def version() -> None:
    """Print the engine version."""
    typer.echo("vendor-engine 0.1.0")


@app.command("seed")
def seed() -> None:
    """Seed the category tree from config/categories.yaml."""
    from vendor_engine.storage.db import session_scope
    from vendor_engine.storage.seed import seed_categories

    with session_scope() as s:
        typer.echo(f"Created {seed_categories(s)} new categories")


@app.command("ingest")
def ingest(sources: list[str] = typer.Argument(..., help="CSV file(s) with a 'url' column, and/or URLs")) -> None:
    """Add vendor websites. Blocklisted domains are rejected before any network request."""
    from vendor_engine.discovery.blocklist import load_blocklist
    from vendor_engine.discovery.csv_import import CsvSource
    from vendor_engine.discovery.base import ManualSource
    from vendor_engine.storage.db import session_scope
    from vendor_engine.storage.repo import ingest_urls

    urls: list[str] = []
    for s in sources:
        urls += list(CsvSource(s).urls()) if s.lower().endswith(".csv") and Path(s).exists() \
            else list(ManualSource([s]).urls())
    with session_scope() as session:
        r = ingest_urls(session, urls, load_blocklist())
    typer.echo(f"added={len(r.added)} duplicates={len(r.duplicates)} blocked={len(r.blocked)} invalid={len(r.invalid)}")
    for raw, reason in r.blocked:
        typer.echo(f"  BLOCKED {raw}: {reason}")
    for raw in r.invalid:
        typer.echo(f"  INVALID {raw}")


@app.command("crawl")
def crawl(max_pages: int = settings.max_pages_per_site, max_depth: int = settings.max_depth,
          limit: int | None = typer.Option(None, help="Max vendors this run"),
          recrawl: bool = typer.Option(False, help="Also re-crawl vendors crawled before"),
          stale_days: int | None = typer.Option(None, help="Crawl never-crawled vendors and those last crawled "
                                                           "more than N days ago (for scheduled runs)"),
          render_js: bool = typer.Option(False, "--render-js", help="Use headless Chromium for JS-only pages "
                                                                   "(requires `pip install .[browser]`)")) -> None:
    """Crawl un-crawled vendors (robots.txt, rate limits and retries applied)."""
    from vendor_engine.crawler.fetcher import Fetcher
    from vendor_engine.crawler.site import crawl_site
    from vendor_engine.storage.db import session_scope
    from vendor_engine.storage.models import CrawlRun, Vendor
    from vendor_engine.storage.enrich import apply_enrichment
    from vendor_engine.storage.repo import save_site_result

    with session_scope() as s:
        q = select(Vendor.id, Vendor.website_url).where(Vendor.status == "active").order_by(Vendor.id)
        if stale_days is not None:
            cutoff = datetime.now(timezone.utc) - timedelta(days=stale_days)
            q = q.where(or_(Vendor.last_crawled_at.is_(None), Vendor.last_crawled_at < cutoff))
        elif not recrawl:
            q = q.where(Vendor.last_crawled_at.is_(None))
        if limit:
            q = q.limit(limit)
        targets = s.execute(q).all()
        run = CrawlRun(config={"max_pages": max_pages, "max_depth": max_depth})
        s.add(run)
        s.flush()
        run_id = run.id
    typer.echo(f"Run {run_id}: crawling {len(targets)} vendor(s)")
    fetcher = Fetcher(settings.user_agent, delay=settings.crawl_delay_seconds)
    if render_js:
        try:
            from vendor_engine.crawler.browser import PlaywrightRenderer
            renderer_cm = PlaywrightRenderer(settings.user_agent)
            import playwright  # noqa: F401
        except ImportError:
            raise typer.BadParameter("--render-js needs Playwright: pip install '.[browser]' && playwright install chromium")
    else:
        renderer_cm = contextlib.nullcontext()
    try:
        with renderer_cm as renderer:
            for vid, url in targets:
                try:
                    site = crawl_site(url, fetcher, max_pages=max_pages, max_depth=max_depth, renderer=renderer)
                    with session_scope() as s:
                        vendor = s.get(Vendor, vid)
                        save_site_result(s, vendor, site, run_id)
                        n = apply_enrichment(s, vendor, site)
                    typer.echo(f"  {url}: {site.status}" + (f" ({site.reason})" if site.reason else "")
                               + (f" categories={n['categories']} brands={n['brands']} products={n['products']}"
                                  if site.status == "ok" else ""))
                except Exception:  # one bad site must never abort the run
                    log.exception("crawl failed vendor_id=%s url=%s", vid, url)
                    typer.echo(f"  {url}: error (see log)")
    finally:
        fetcher.close()
        with session_scope() as s:
            s.get(CrawlRun, run_id).finished_at = datetime.now(timezone.utc)
    from vendor_engine.dedupe.scan import scan_duplicates
    with session_scope() as s:
        typer.echo(f"Duplicate scan: {scan_duplicates(s)} new candidate pair(s) pending review")


@app.command("summary")
def summary(run_id: int | None = None) -> None:
    """Extraction summary for a crawl run (default: latest)."""
    from vendor_engine.storage.db import session_scope
    from vendor_engine.summary import build_summary

    with session_scope() as s:
        r = build_summary(s, run_id)
    if r["run_id"] is None:
        typer.echo("No crawl runs yet")
        return
    t = r["totals"]
    typer.echo(f"Run {r['run_id']}: ok={t['ok']} failed={t['failed']} skipped_tos_review={t['skipped_tos_review']}")
    for v in r["vendors"]:
        flags = "".join(k[0].upper() if v[k] else "-" for k in ("name", "phone", "email", "address"))
        typer.echo(f"  {v['domain']:<35} {v['status']:<19} pages {v['pages_ok']}/{v['pages_total']}  "
                   f"[{flags}] cats={v['categories']} brands={v['brands']} {v['reason'] or ''}")
    c = r["completeness"]
    typer.echo("Completeness (ok vendors): " + ", ".join(f"{k}={c[k]:.0%}" for k in c))
    typer.echo(f"Pending duplicate pairs: {r['pending_duplicates']}")
    typer.echo("Flags: N=name P=phone E=email A=address; brands = supplier claims only (not mere mentions)")


@app.command("export")
def export(fmt: str = typer.Option("csv", "--format", help="csv|excel|json"),
           out: Path = typer.Option(Path("exports/vendors.csv"), "--out"),
           locality: str | None = None, verification: str | None = None, category: str | None = None,
           review_sheet: bool = typer.Option(False, help="Add blank review_* columns for manual accuracy review")) -> None:
    """Export vendors with source URLs, confidence and missing-field flags."""
    from vendor_engine.export.exporter import vendors_dataframe, write_export
    from vendor_engine.storage.db import session_scope

    with session_scope() as s:
        df = vendors_dataframe(s, locality, verification, category, review_sheet)
    typer.echo(f"Wrote {len(df)} vendor(s) to {write_export(df, out, fmt)}")


verify = typer.Typer(help="Manual verification workflow (digitally_listed -> contact_verified -> field_verified)")
app.add_typer(verify, name="verify")


@verify.command("set")
def verify_set(vendor_id: int, level: str = typer.Option(..., help="contact_verified | field_verified | digitally_listed"),
               by: str = typer.Option("", "--by", help="Who verified"),
               notes: str = typer.Option("", help="What was checked and how"),
               doc: list[str] = typer.Option([], "--doc", help="Document collected (repeatable)"),
               confirm: str = typer.Option("", help="Comma list of fields independently confirmed: "
                                                    "business_name,phone,email,address,city,postal_code"),
               next_in_days: int | None = typer.Option(None, help="Days until re-verification is due")) -> None:
    """Record a verification (append-only). Confirmed fields are marked verified and protected from overwrite."""
    from vendor_engine.storage.db import session_scope
    from vendor_engine.verification.workflow import DISCLAIMER, LABELS, VerificationError, record_verification

    try:
        with session_scope() as s:
            r = record_verification(s, vendor_id, level, by, notes, doc,
                                    [f.strip() for f in confirm.split(",") if f.strip()], next_in_days)
            due = r.verification.next_verification_at
            typer.echo(f"Vendor {vendor_id}: {LABELS[level]}; {r.confirmed_rows} provenance row(s) marked verified; "
                       f"next verification: {due.date() if due else 'not scheduled'}")
    except VerificationError as e:
        raise typer.BadParameter(str(e))
    typer.echo(DISCLAIMER)


@verify.command("show")
def verify_show(vendor_id: int) -> None:
    """Verification history for a vendor."""
    from vendor_engine.storage.db import session_scope
    from vendor_engine.storage.models import Vendor
    from vendor_engine.verification.workflow import LABELS, history

    with session_scope() as s:
        v = s.get(Vendor, vendor_id)
        if v is None:
            raise typer.BadParameter(f"vendor {vendor_id} not found")
        typer.echo(f"[{v.id}] {v.canonical_name or v.domain}: {LABELS[v.verification_level]}")
        for h in history(s, vendor_id):
            typer.echo(f"  {h.verified_at.date() if h.verified_at else '-'}  {LABELS[h.level]}  by={h.verified_by}  "
                       f"notes={h.notes!r}  docs={(h.documents or {}).get('files')}  "
                       f"confirmed={(h.documents or {}).get('confirmed_fields')}")


@verify.command("due")
def verify_due() -> None:
    """Verified vendors whose re-verification date has passed."""
    from vendor_engine.storage.db import session_scope
    from vendor_engine.verification.workflow import LABELS, due_for_reverification

    with session_scope() as s:
        rows = due_for_reverification(s)
        if not rows:
            typer.echo("Nothing due")
        for v, h in rows:
            typer.echo(f"[{v.id}] {v.canonical_name or v.domain}  {LABELS[v.verification_level]}  "
                       f"due since {h.next_verification_at.date()}")


@app.command("freshness")
def freshness(fresh_days: int = 30, stale_days: int = 90) -> None:
    """Data freshness: how long since each vendor was last crawled."""
    from vendor_engine.freshness import build_freshness
    from vendor_engine.storage.db import session_scope

    with session_scope() as s:
        r = build_freshness(s, fresh_days, stale_days)
    c = r["counts"]
    typer.echo(f"fresh(<={fresh_days}d)={c['fresh']}  aging(<={stale_days}d)={c['aging']}  "
               f"stale(>{stale_days}d)={c['stale']}  never_crawled={c['never']}")
    for d in r["domains"]["stale"] + r["domains"]["never"]:
        typer.echo(f"  needs crawl: {d}")


@app.command("api")
def api(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the REST API (needs API_KEYS). Bind to localhost and put a TLS reverse proxy in front."""
    import uvicorn

    from vendor_engine.api.app import create_app

    try:
        application = create_app()
    except RuntimeError as e:
        raise typer.BadParameter(str(e))
    uvicorn.run(application, host=host, port=port)


@app.command("demo")
def demo(host: str = "127.0.0.1", port: int = 8080) -> None:
    """Run the public read-only demo page (filters + CSV of name, phone, address). Set DEMO_PASSWORD to protect it."""
    import uvicorn

    from vendor_engine.public.app import create_app

    uvicorn.run(create_app(), host=host, port=port)


@app.command("demo-export")
def demo_export(out: Path = typer.Option(Path("site"), help="Folder to write (upload it to Netlify or any static host)")) -> None:
    """Write a static, server-less copy of the demo (index.html + data.json) from the current database."""
    from vendor_engine.public.static_site import build_static_site
    from vendor_engine.storage.db import session_scope

    with session_scope() as session:
        r = build_static_site(session, out)
    typer.echo(f"Wrote {r['vendors']} vendors to {r['path']}/ (index.html, data.json). Upload that folder to your static host.")


@app.command("openapi")
def openapi(out: Path = Path("docs/openapi.json")) -> None:
    """Write the OpenAPI spec (the contract for the Rails client)."""
    import json

    from vendor_engine.api.app import create_app

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(create_app(["spec-only"]).openapi(), indent=2, sort_keys=True) + "\n")
    typer.echo(f"Wrote {out}")


@app.command("worker")
def worker(once: bool = typer.Option(False, help="Process due jobs then exit"),
           poll_seconds: int = 10, render_js: bool = typer.Option(False, "--render-js")) -> None:
    """Process queued crawl jobs. Run exactly ONE worker so per-domain rate limits hold."""
    import time

    from vendor_engine.crawler.fetcher import Fetcher
    from vendor_engine.jobs.queue import claim_next, run_job
    from vendor_engine.storage.db import session_scope
    from vendor_engine.storage.models import CrawlJob, CrawlRun

    renderer_cm = contextlib.nullcontext()
    if render_js:
        from vendor_engine.crawler.browser import PlaywrightRenderer
        renderer_cm = PlaywrightRenderer(settings.user_agent)
    fetcher = Fetcher(settings.user_agent, delay=settings.crawl_delay_seconds)
    with session_scope() as s:
        run = CrawlRun(config={"mode": "worker"})
        s.add(run)
        s.flush()
        run_id = run.id
    done = 0
    try:
        with renderer_cm as renderer:
            while True:
                with session_scope() as s:
                    job = claim_next(s)
                    job_id = job.id if job else None
                if job_id is None:
                    if once:
                        break
                    time.sleep(poll_seconds)
                    continue
                with session_scope() as s:
                    j = run_job(s, s.get(CrawlJob, job_id), fetcher, run_id, renderer)
                    typer.echo(f"job {j.id} vendor {j.vendor_id}: {j.state} ({j.result_status or j.last_error})")
                done += 1
    except KeyboardInterrupt:
        typer.echo("stopping")
    finally:
        fetcher.close()
        with session_scope() as s:
            s.get(CrawlRun, run_id).finished_at = datetime.now(timezone.utc)
    typer.echo(f"{done} job(s) processed")


@app.command("takedown")
def takedown(vendor_id: int, reason: str = typer.Option(..., help="Who asked and when (kept in the tombstone)")) -> None:
    """Erase a vendor's collected data on request; the domain stays as a tombstone so it is not re-ingested."""
    from vendor_engine.storage.db import session_scope
    from vendor_engine.takedown import TakedownError, takedown_vendor

    try:
        with session_scope() as s:
            ids = takedown_vendor(s, vendor_id, reason)
    except TakedownError as e:
        raise typer.BadParameter(str(e))
    typer.echo(f"Purged vendor row(s): {ids}")


places = typer.Typer(help="Google Places discovery: small daily runs under hard call budgets")
app.add_typer(places, name="places")


def _places_budget(session):
    from vendor_engine.discovery.places_budget import PlacesBudget

    return PlacesBudget(session, settings.places_search_daily_limit, settings.places_details_daily_limit,
                        settings.places_details_monthly_limit)


@places.command("run")
def places_run(max_queries: int | None = typer.Option(None, help="Searches this run (default from settings)"),
               max_pages: int | None = typer.Option(None, help="Result pages per search (20 places each)"),
               enqueue: bool = typer.Option(True, help="Queue crawl jobs for newly found vendors"),
               dry_run: bool = typer.Option(False, help="Show the plan and remaining budget; call nothing")) -> None:
    """One discovery run: search -> look up websites for NEW places only -> ingest -> queue crawls."""
    from vendor_engine.discovery.blocklist import load_blocklist
    from vendor_engine.discovery.places_budget import SKU_DETAILS, SKU_SEARCH
    from vendor_engine.discovery.places_client import PlacesClient
    from vendor_engine.discovery.places_planner import next_queries
    from vendor_engine.discovery.places_run import run_discovery
    from vendor_engine.storage.db import SessionLocal

    with SessionLocal() as s:
        budget = _places_budget(s)
        queries = next_queries(s, max_queries or settings.places_queries_per_run)
        if dry_run:
            typer.echo(f"Would run {len(queries)} search(es):")
            for q in queries:
                typer.echo(f"  {q}")
            typer.echo(f"Budget left today: searches={budget.remaining(SKU_SEARCH)} "
                       f"website lookups={budget.remaining(SKU_DETAILS)} (month used: {budget.used_month(SKU_DETAILS)}"
                       f"/{settings.places_details_monthly_limit})")
            return
        if not settings.google_places_api_key:
            raise typer.BadParameter("GOOGLE_PLACES_API_KEY is not set (nothing was called)")
        client = PlacesClient(settings.google_places_api_key)
        try:
            rep = run_discovery(s, client, budget, queries, load_blocklist(),
                                max_pages or settings.places_max_pages, settings.places_backlog_max, enqueue)
        finally:
            client.close()
    typer.echo(f"searches={rep.search_calls} queries_done={rep.queries_run} new_places={rep.new_places} "
               f"website_lookups={rep.details_calls}")
    typer.echo(f"ingested={rep.ingested} duplicate={rep.duplicate} blocked={rep.blocked} no_website={rep.no_website} "
               f"gone={rep.gone} crawl_jobs_queued={rep.jobs_queued}")
    if rep.stopped_reason:
        typer.echo(f"stopped early: {rep.stopped_reason}")


@places.command("status")
def places_status() -> None:
    """Budget used, candidate pipeline and query coverage."""
    from sqlalchemy import func

    from vendor_engine.discovery.places_budget import SKU_DETAILS, SKU_SEARCH
    from vendor_engine.discovery.places_planner import load_plan
    from vendor_engine.storage.db import SessionLocal
    from vendor_engine.storage.models import PlaceCandidate, PlacesQuery

    with SessionLocal() as s:
        b = _places_budget(s)
        typer.echo(f"website lookups: today {b.used_today(SKU_DETAILS)}/{settings.places_details_daily_limit}, "
                   f"month {b.used_month(SKU_DETAILS)}/{settings.places_details_monthly_limit}")
        typer.echo(f"searches:        today {b.used_today(SKU_SEARCH)}/{settings.places_search_daily_limit}")
        counts = dict(s.execute(select(PlaceCandidate.status, func.count()).group_by(PlaceCandidate.status)).all())
        typer.echo("candidates: " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none yet"))
        done = s.scalar(select(func.count()).select_from(PlacesQuery)) or 0
        typer.echo(f"queries run at least once: {done}/{len(load_plan()[0])}")
        typer.echo(f"API key configured: {'yes' if settings.google_places_api_key else 'no'}")


dupes = typer.Typer(help="Duplicate detection and manual review (nothing merges automatically)")
app.add_typer(dupes, name="dupes")


@dupes.command("scan")
def dupes_scan() -> None:
    """Find likely duplicate vendor pairs and queue them for review."""
    from vendor_engine.dedupe.scan import scan_duplicates
    from vendor_engine.storage.db import session_scope

    with session_scope() as s:
        typer.echo(f"{scan_duplicates(s)} new candidate pair(s) pending review")


@dupes.command("list")
def dupes_list() -> None:
    """Show pending duplicate candidates, highest score first."""
    from vendor_engine.dedupe.review import pending_candidates
    from vendor_engine.storage.db import session_scope
    from vendor_engine.storage.models import Vendor

    with session_scope() as s:
        items = pending_candidates(s)
        if not items:
            typer.echo("No pending duplicate candidates")
        for c in items:
            a, b = s.get(Vendor, c.vendor_a_id), s.get(Vendor, c.vendor_b_id)
            sg = c.signals or {}
            typer.echo(f"#{c.id} score={c.score:.2f}  [{a.id}] {a.canonical_name or a.domain}  <->  "
                       f"[{b.id}] {b.canonical_name or b.domain}")
            typer.echo(f"     name_sim={sg.get('name_similarity')} shared_phones={sg.get('shared_phones')} "
                       f"address_overlap={sg.get('address_overlap')} {'; '.join(sg.get('notes', []))}")


@dupes.command("resolve")
def dupes_resolve(candidate_id: int, action: str = typer.Argument(..., help="merge | not_duplicate"),
                  by: str = typer.Option(..., "--by", help="Reviewer name"),
                  winner: int | None = typer.Option(None, help="Vendor id to keep when merging")) -> None:
    """Resolve one candidate. Merge copies the loser's data to the winner and marks the loser 'merged'."""
    from vendor_engine.dedupe.review import resolve
    from vendor_engine.storage.db import session_scope

    with session_scope() as s:
        c = resolve(s, candidate_id, action, by, winner)
        typer.echo(f"Candidate #{c.id}: {c.status}")


@app.command("accuracy")
def accuracy(reviewed_csv: Path) -> None:
    """Per-field accuracy from a manually reviewed export (the go/no-go gate before scaling)."""
    from vendor_engine.accuracy import compute_accuracy

    for col, r in compute_accuracy(str(reviewed_csv)).items():
        acc = "n/a" if r["accuracy"] is None else f"{r['accuracy']:.0%}"
        verdict = "not reviewed" if r["meets_target"] is None else ("PASS" if r["meets_target"] else "FAIL")
        tgt = "" if r["target"] is None else f" (target {r['target']:.0%}: {verdict})"
        typer.echo(f"{col:<24} {r['correct']}/{r['reviewed']} = {acc}{tgt}")


if __name__ == "__main__":
    app()
