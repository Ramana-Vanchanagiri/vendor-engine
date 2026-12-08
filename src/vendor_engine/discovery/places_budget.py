"""Hard call budgets, persisted in the DB. Each call is counted BEFORE it is made and committed immediately,
so a crash mid-run can never under-count. Backstop this with a daily quota set in Google Cloud Console."""
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from vendor_engine.storage.models import ApiUsage

PROVIDER = "google_places"
SKU_SEARCH = "text_search_ids_only"
SKU_DETAILS = "details_website"


class PlacesBudget:
    def __init__(self, session: Session, search_daily: int, details_daily: int, details_monthly: int,
                 today: date | None = None):
        self.s, self.today = session, today or date.today()
        self.limits = {SKU_SEARCH: {"daily": search_daily, "monthly": None},
                       SKU_DETAILS: {"daily": details_daily, "monthly": details_monthly}}

    def used_today(self, sku: str) -> int:
        return self.s.scalar(select(ApiUsage.count).where(ApiUsage.provider == PROVIDER, ApiUsage.sku == sku,
                                                          ApiUsage.day == self.today)) or 0

    def used_month(self, sku: str) -> int:
        first = self.today.replace(day=1)
        return self.s.scalar(select(func.coalesce(func.sum(ApiUsage.count), 0)).where(
            ApiUsage.provider == PROVIDER, ApiUsage.sku == sku, ApiUsage.day >= first)) or 0

    def remaining(self, sku: str) -> int:
        lim = self.limits[sku]
        left = lim["daily"] - self.used_today(sku)
        if lim["monthly"] is not None:
            left = min(left, lim["monthly"] - self.used_month(sku))
        return max(0, left)

    def spend(self, sku: str) -> bool:
        """Reserve one call. Returns False (and records nothing) when the budget is exhausted."""
        if self.remaining(sku) <= 0:
            return False
        row = self.s.scalar(select(ApiUsage).where(ApiUsage.provider == PROVIDER, ApiUsage.sku == sku,
                                                   ApiUsage.day == self.today))
        if row is None:
            self.s.add(ApiUsage(provider=PROVIDER, sku=sku, day=self.today, count=1))
        else:
            row.count += 1
        self.s.commit()  # persist the reservation before the network call
        return True
