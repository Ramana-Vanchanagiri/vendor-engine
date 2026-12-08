from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import Vendor


def build_freshness(session: Session, fresh_days: int = 30, stale_days: int = 90,
                    now: datetime | None = None) -> dict:
    """Buckets active vendors by days since last crawl: fresh, aging, stale, never."""
    now = now or datetime.now(timezone.utc)
    buckets = {"fresh": [], "aging": [], "stale": [], "never": []}
    for v in session.scalars(select(Vendor).where(Vendor.status == "active").order_by(Vendor.id)):
        if v.last_crawled_at is None:
            buckets["never"].append(v.domain)
            continue
        age = now - v.last_crawled_at
        key = "fresh" if age <= timedelta(days=fresh_days) else "aging" if age <= timedelta(days=stale_days) else "stale"
        buckets[key].append(v.domain)
    return {"counts": {k: len(x) for k, x in buckets.items()}, "domains": buckets,
            "fresh_days": fresh_days, "stale_days": stale_days}
