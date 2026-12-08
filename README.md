# vendor-engine
Vendor intelligence data engine (Hyderabad interior industry). See the plan for design details.

    uv venv --python 3.12 && uv pip install -e ".[dev]"
    cp .env.example .env
    docker compose up -d db
    alembic upgrade head
    vendor-engine seed
    pytest

Status: Phase 4 complete + Places discovery built (needs a Google API key to run). Next: first real-data accuracy run.

## Usage
    vendor-engine ingest urls.csv        # CSV with a 'url' column; blocklisted domains rejected pre-fetch
    vendor-engine crawl --limit 20       # robots.txt, 2s/domain delay, retries on 5xx/timeouts only
    vendor-engine summary                # ok / failed / skipped per site + field completeness
    vendor-engine export --format csv --out exports/vendors.csv

Blocklist: `config/blocklist.yaml`. Marketplace-hosted storefronts are also detected after the
homepage fetch and skipped (`needs_tos_review`). Tests use only SYNTHETIC fixtures.

## Phase 2 commands
    vendor-engine dupes scan|list           # nothing merges automatically
    vendor-engine dupes resolve ID merge --by NAME [--winner VENDOR_ID]   # or: not_duplicate
    vendor-engine export --review-sheet     # adds blank review_* columns for the manual accuracy check
    vendor-engine accuracy reviewed.csv     # per-field accuracy vs targets (go/no-go before scaling)

Brand/product claim types: `listed_on_product_page` and `stated_supplier` are supplier claims;
`mentioned_only` is kept for review but exported separately (`brands_mentioned_only`).
Config: config/categories.yaml (keywords), config/brands.yaml (brand dictionary).

## Phase 3 commands
    vendor-engine crawl --render-js            # headless Chromium only for JS-only pages (pip install '.[browser]' && playwright install chromium)
    vendor-engine crawl --stale-days 30        # never-crawled + older than 30 days (for cron)
    vendor-engine freshness                    # fresh/aging/stale/never buckets
    vendor-engine verify set ID --level contact_verified --by NAME --notes "..." --confirm business_name,phone --doc FILE
    vendor-engine verify show ID | verify due
Rendered values are stored with method `rendered_*` and extraction method `playwright`.
Deployment: see deploy/README.md (Dockerfile, docker-compose.prod.yml, cron, backups).

## Phase 4: API and jobs
    API_KEYS=<key> vendor-engine api --port 8000   # refuses to start without keys; docs at /docs
    vendor-engine worker                           # processes queued crawl jobs (run exactly ONE)
    vendor-engine openapi                          # regenerate docs/openapi.json
    vendor-engine takedown ID --reason "who/when"  # erase data on request; domain kept as a tombstone
See docs/rails-integration.md. Prod compose runs `db`, `api` (loopback only) and `worker`.
`categorize/llm.py` is an optional classifier hook: no provider is wired in and nothing is sent anywhere by default.

## Google Places discovery
    vendor-engine places run --dry-run   # plan + remaining budget, calls nothing
    vendor-engine places run             # daily: ID-only searches, website lookups for NEW places only, ingest, queue crawls
    vendor-engine places status
Hard daily/monthly call budgets, stores only place_id + the vendor's website. See docs/places.md (setup, legal note).
