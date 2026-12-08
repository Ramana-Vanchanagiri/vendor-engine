# Hosting the demo for free: Neon (database) + GitHub Actions (daily job) + Netlify (static site)

The demo page is a **static site** (`vendor-engine demo-export`): `index.html` + `data.json`. Filters and the CSV
download run in the visitor's browser. Nothing public talks to Google or to the database.

## A. Put it on Netlify right now (no database needed)
1. `vendor-engine demo-export --out site`
2. In Netlify, create a new site by uploading the `site/` folder (Netlify's drag-and-drop deploy).
3. The site is marked `noindex` and has `robots.txt`; keep the link private. Anyone with the link can read
   `data.json` (the same public data shown on the page).
Re-run steps 1 and 2 to update it.

## A2. Let Netlify deploy from your private GitHub repo (no Netlify token needed)
The daily job pushes only the built site to a branch called `published-site` (one replaceable commit; `main` stays code-only).
1. Run the `daily-refresh` workflow once, so the `published-site` branch exists.
2. Netlify > Add new project > Import from Git > GitHub > "Configure the Netlify app on GitHub" > grant access to
   **only** the `vendor-engine` repo (this gives Netlify read access to it).
3. Pick `vendor-engine`, set **Branch to deploy = `published-site`**, leave **Build command empty**, **Publish directory = `/`** (root).
4. Each daily run updates the branch and Netlify redeploys automatically. `NETLIFY_AUTH_TOKEN` / `NETLIFY_SITE_ID` are then optional.
Do not point Netlify at `main`: it would publish the repo's own files, not the demo.

## B. Daily automatic refresh (needs a hosted database, because GitHub's runners start empty every day)
1. **Neon**: create a free project, copy the connection string (`postgresql://...`; the engine converts the prefix).
2. **Copy your local data to Neon once** (Docker must be running; never paste the URL into chat):
   ```
   export NEON_URL='postgresql://...'
   docker compose exec -T db pg_dump -U vendor --no-owner --no-acl vendor_engine \
     | docker run --rm -i postgres:16 psql "$NEON_URL"
   ```
3. **GitHub repo** (private) > Settings > Secrets and variables > Actions:
   - Secrets: `DATABASE_URL` (Neon), `GOOGLE_PLACES_API_KEY`, `USER_AGENT` (real bot page + contact email),
     `NETLIFY_AUTH_TOKEN` (Netlify > User settings > Applications > Personal access tokens), `NETLIFY_SITE_ID`
     (Site configuration > Site ID).
   - Variable: `ENABLE_DAILY` = `true`.
4. Actions tab > "daily-refresh" > **Run workflow** once by hand and read the log. After that it runs daily.

Notes: GitHub pauses scheduled workflows in public repos after about 60 days without repository activity; keep the
repo private or push now and then. The Places budget limits (daily 30 lookups, monthly 900) apply inside the engine.
The workflow never prints secrets, and it stops early if `DATABASE_URL` or `USER_AGENT` is missing.
