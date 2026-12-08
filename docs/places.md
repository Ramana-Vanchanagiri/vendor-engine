# Google Places discovery

Finds new vendor websites automatically with a few small calls per day. Everything below is built and tested against
SIMULATED Google responses; **it has not been run with a real key yet** (see "First real run").

## What a daily run does (`vendor-engine places run`)
1. **Search (ID-only):** a handful of queries like `plywood shop in Kukatpally, Hyderabad`, taken in the order of
   `config/places_queries.yaml` x `config/localities.yaml` (plywood across all localities first, then laminate, ...).
   Field mask is exactly `places.id,nextPageToken`. A query is not repeated for 30 days.
2. **Website lookup, NEW places only:** one Place Details call per never-seen place_id, field mask exactly `websiteUri`.
   This is the paid SKU, so it has the hard budget below.
3. **Ingest:** the website goes through the normal ingest path: blocklist (Justdial, IndiaMART, Google, Facebook,
   Instagram, ...), duplicate-by-domain, takedown tombstones. Vendors found this way get source type `api`.
4. **Queue crawls:** new vendors get crawl jobs; the always-on `worker` picks them up (robots.txt, rate limits, etc.).

## What is stored from Google
- **Stored:** `place_id` (Google lets you cache it), our own status/bookkeeping, and the vendor's **website URL**
  (as the vendor's `website_url`).
- **Never stored:** Google's name, address, phone, rating, coordinates or any other Places content. Everything else
  about a vendor must come from crawling its own website. A test (`test_only_place_id_and_bookkeeping_columns_exist...`)
  fails if a column for Google data is ever added.
- **Open legal question:** whether keeping the website URL Google returned counts as caching Google content is not
  settled by Google's terms as far as I could verify. Have this checked before commercial use. If the answer is "no",
  the fallback is to keep only `place_id` and re-fetch the website at each crawl (not implemented).

## Budgets (hard stops, persisted in the DB, counted *before* each call)
| Setting (env) | Default |
|---|---|
| `PLACES_DETAILS_DAILY_LIMIT` | 30 website lookups/day |
| `PLACES_DETAILS_MONTHLY_LIMIT` | 900 (kept under the ~1,000 free calls/month; **verify in Cloud Console**) |
| `PLACES_SEARCH_DAILY_LIMIT` | 40 ID-only searches/day |
| `PLACES_QUERIES_PER_RUN` / `PLACES_MAX_PAGES` | 5 queries, 1 page (20 places) each |
| `PLACES_BACKLOG_MAX` | 200: stop searching while this many places wait for a lookup |

The run stops immediately on 401/403 (bad key / API off / billing off) and 429 (rate limit), and after 3 consecutive
server errors. Failed lookups stay `new` and are retried the next day. `vendor-engine places status` shows usage.

## Setup when you have a key
1. In Google Cloud: create a project, **enable "Places API (New)"**, enable billing.
2. Create an API key and **restrict it to Places API (New)** (and to your server's IP if it is fixed).
3. In the console also set a **daily quota** on Places API requests and a **budget alert** - a second safety net that
   does not depend on this code.
4. Put the key in `.env.prod` as `GOOGLE_PLACES_API_KEY` (never in git). Only the one-off `engine` container receives it;
   `api` and `worker` do not.
5. Cron: `deploy/crontab.example` already has the daily `places run` line.

## First real run (do this once, by hand)
    vendor-engine places run --dry-run          # shows the queries and remaining budget; calls nothing
    vendor-engine places run --max-queries 1    # one real search; check `places status` and the Cloud Console usage
Confirm in the Cloud Console that the search was billed as an ID-only/free SKU and the lookups as the expected SKU. If the
response shape or SKU differs from what is assumed here, fix it before running daily.
