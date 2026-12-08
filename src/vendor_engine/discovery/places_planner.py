"""Rotating query plan: which "<term> in <locality>, <city>" searches to run today."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import PlacesQuery

_CFG = Path(__file__).resolve().parents[3] / "config"


def load_plan(config_dir: Path = _CFG) -> tuple[list[str], int]:
    cfg = yaml.safe_load((config_dir / "places_queries.yaml").read_text())
    localities = yaml.safe_load((config_dir / "localities.yaml").read_text())["localities"]
    # Area by area: every term is searched in one area before moving to the next, so a small run gives a varied
    # directory (many categories) instead of one category everywhere. `priority_localities` go first.
    priority = [x for x in cfg.get("priority_localities", []) if x in localities]
    ordered = priority + [x for x in localities if x not in priority]
    queries = [f"{t} in {loc}, {cfg['city']}" for loc in ordered for t in cfg["terms"]]
    return queries, int(cfg.get("rerun_after_days", 30))


def next_queries(session: Session, limit: int, all_queries: list[str] | None = None,
                 rerun_after_days: int | None = None, now: datetime | None = None) -> list[str]:
    """Never-run queries first (in plan order), then those not run within the re-run window (oldest first)."""
    if all_queries is None:
        all_queries, days = load_plan()
        rerun_after_days = rerun_after_days if rerun_after_days is not None else days
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=rerun_after_days if rerun_after_days is not None else 30)
    last = {q: t for q, t in session.execute(select(PlacesQuery.query, PlacesQuery.last_run_at))}
    fresh = [q for q in all_queries if q not in last]
    stale = sorted((q for q in all_queries if q in last and (last[q] is None or last[q] < cutoff)),
                   key=lambda q: last[q] or datetime.min.replace(tzinfo=timezone.utc))
    return (fresh + stale)[:limit]
