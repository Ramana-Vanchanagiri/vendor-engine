# Deploying to a single VPS

Recommended: 1 small VPS in India (e.g. AWS Lightsail/EC2 `ap-south-1` Mumbai, or DigitalOcean Bangalore).
2 GB RAM is enough for plain crawling; use >= 4 GB if you enable the browser fallback (`INSTALL_BROWSER=1`).
Rough cost: a few hundred to a couple of thousand INR/month. Check current provider pricing.

1. Create the server, enable the firewall so only SSH (22) is open. The database is not published.
2. Install Docker + Compose plugin; clone this repo to `/opt/vendor-engine`.
3. `cp .env.prod.example .env.prod` and fill in `POSTGRES_PASSWORD` and a real `USER_AGENT` with contact info.
4. Start the database and prepare the schema:

       docker compose --env-file .env.prod -f docker-compose.prod.yml up -d db
       docker compose --env-file .env.prod -f docker-compose.prod.yml --profile tools run --rm engine alembic upgrade head
       docker compose --env-file .env.prod -f docker-compose.prod.yml --profile tools run --rm engine vendor-engine seed

5. Start the services: `docker compose --env-file .env.prod -f docker-compose.prod.yml up -d db api worker` (set `API_KEYS` in `.env.prod`; the API listens on 127.0.0.1:8000 only, so put a TLS reverse proxy in front). Use the engine
   `vendor-engine ingest urls.csv`, `crawl`, `summary`, `export`, `dupes ...`, `verify ...`, `freshness`.
6. Schedule with `deploy/crontab.example` (re-crawl stale vendors, nightly backup, weekly freshness).
7. Test a restore at least once: `gunzip -c backup.sql.gz | docker compose ... exec -T db psql -U vendor vendor_engine`.

Before collecting real data commercially: legal review for India's DPDP Act (business contact details of sole
proprietors can be personal data), and a published takedown/contact page that your USER_AGENT points to.
