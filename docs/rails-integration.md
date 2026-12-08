# Integrating with the Rails app

The engine exposes a REST API (FastAPI). The contract is `docs/openapi.json` (regenerate: `vendor-engine openapi`);
interactive docs are served at `/docs` when the API runs. Run it with `vendor-engine api` (or the `api` compose
service), bind it to localhost / a private network and put a TLS reverse proxy in front.

## Auth
Every endpoint except `GET /health` needs `X-API-Key: <key>`. Keys come from `API_KEYS` (comma-separated). The API
refuses to start with no keys. Give Rails its own key so it can be rotated independently.

## Endpoints
| | |
|---|---|
| `GET /vendors` | `limit` (<=200), `offset`, `category` (a parent slug includes its children), `locality`, `verification`, `q` |
| `GET /vendors/{id}` | detail incl. products, sources, category evidence, verification history. `410` = removed on request |
| `GET /vendors/{id}/provenance?field=phone` | where each value came from: source URL, method, confidence, verified flag |
| `GET /categories` | tree (`parent_slug`) |
| `POST /ingest` | add websites (blocklisted / removed domains are reported, never fetched) |
| `POST /submissions` | vendor-submitted listing; `consent: true` required |
| `POST /jobs/crawl`, `GET /jobs`, `GET /jobs/{id}` | async crawl queue; poll `state` (`pending→running→done|failed`) |
| `GET /duplicates`, `POST /duplicates/{id}/resolve` | manual duplicate review (nothing merges automatically) |
| `POST /vendors/{id}/verify` | record contact/field verification |
| `POST /vendors/{id}/takedown` | erase a vendor's data on request (also purges vendors merged into it) |
| `GET /export?format=csv|json|excel` | same filters as the list |

## Rules the UI must follow
- **Brands:** show `brands` (supplier claims: `listed_on_product_page`, `stated_supplier`). Never present
  `brands_mentioned_only` as brands the vendor supplies.
- **Trust labels:** show `data_origin` (`public_website`, `vendor_submitted`, `contact_verified`, `field_verified`)
  and the `verification.disclaimer` text. Vendor-provided or crawled data is not independently verified.
- **Missing data is null/empty** - do not fill it in client-side.
- **Jobs are asynchronous:** a `202` means queued. A job `done` with `result_status` `failed` / `skipped_tos_review`
  is a site-level outcome, not an engine error; read `result_reason`.
- A submission for an already-listed vendor is recorded for review and does **not** change that vendor's record.

## Example client (illustrative, not run against Rails)
```ruby
conn = Faraday.new(url: ENV.fetch("VENDOR_ENGINE_URL"), headers: { "X-API-Key" => ENV.fetch("VENDOR_ENGINE_KEY") }) do |f|
  f.request :json
  f.response :json
  f.response :raise_error
end
page = conn.get("/vendors", { category: "plywood", locality: "Kukatpally", limit: 50 }).body
page["items"].each { |v| puts "#{v['business_name']} (#{v['data_origin']})" }
```
