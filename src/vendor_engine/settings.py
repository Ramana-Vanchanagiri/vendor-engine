from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://vendor:vendor_dev_only@localhost:5433/vendor_engine"
    user_agent: str = "VendorEngineBot/0.1 (+https://example.com/bot)"
    crawl_delay_seconds: float = 2.0
    max_pages_per_site: int = 15
    max_depth: int = 2
    api_keys: str = ""          # comma-separated; the API refuses to start without at least one
    job_max_attempts: int = 3
    job_stale_minutes: int = 30
    # Google Places (New). The key is read from GOOGLE_PLACES_API_KEY and is never logged or stored.
    google_places_api_key: str = ""
    places_search_daily_limit: int = 40        # ID-only Text Search calls per day
    places_details_daily_limit: int = 30       # website lookups per day (the paid SKU)
    places_details_monthly_limit: int = 900    # stays under the ~1,000 free calls/month (verify in Cloud Console)
    places_queries_per_run: int = 5
    places_max_pages: int = 1                  # pages per query (20 results each)
    places_backlog_max: int = 200              # stop searching while this many places await a website lookup

    # Public demo app (read-only). If DEMO_PASSWORD is set, the page asks for it (HTTP Basic, any username).
    demo_password: str = ""
    demo_name: str = "Interior Sourcebook"
    demo_tagline: str = "Hyderabad's trade directory for interior materials and makers"
    demo_require_complete: bool = True   # list only vendors that have a name, a phone and an address
    demo_max_rows: int = 200
    demo_csv_max_rows: int = 1000
    demo_requests_per_minute: int = 60

    @field_validator("database_url")
    @classmethod
    def _driver(cls, v: str) -> str:
        """Hosted databases (Neon etc.) hand out postgres:// or postgresql:// URLs; we use the psycopg 3 driver."""
        for prefix in ("postgres://", "postgresql://"):
            if v.startswith(prefix):
                return "postgresql+psycopg://" + v[len(prefix):]
        return v

    @property
    def api_key_list(self) -> list[str]:
        return [k.strip() for k in self.api_keys.split(",") if k.strip()]


settings = Settings()
