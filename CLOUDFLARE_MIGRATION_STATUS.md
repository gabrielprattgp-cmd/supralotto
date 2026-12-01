# Cloudflare migration staging status

## Prepared

- Added an isolated Worker config at `wrangler.staging.jsonc`; the live
  `wrangler.jsonc` and current Render proxy are untouched.
- Added a Python Worker entry point at `backend/worker.py` for Flask, D1 health
  checks, and the existing static frontend.
- Added D1 connection selection for the main SQLAlchemy repository and routed
  the existing Google Sheets repository through the same database backend.
- Added D1-backed memory snapshot storage and a second schema file at
  `migrations/0002_memory_schema.sql`.
- The staging D1 database is `supralotto-migration-staging` with ID
  `d913bae7-8d7c-4acb-b0ca-67d01dd9b4ec`.
- Both checked-in schema files have now been applied directly to staging D1.
  The database has the 11 app tables from the first schema plus the 11 AI
  memory/snapshot tables from the second schema (Cloudflare also lists one
  internal `_cf_KV` table). The schema is still empty of application records.
- Wrangler is authenticated, and a new random `SESSION_SECRET` is stored only
  on the staging Worker resource.

## Not cut over

- The D1 database currently contains schema only; no Neon rows or AI memory
  records have been imported.
- `0001_initial.sql` was applied directly with `wrangler d1 execute`, so it is
  not recorded in Wrangler's migration ledger. Do not run `wrangler d1
  migrations apply` against this database as-is; it would try to recreate the
  first schema. Apply subsequent checked-in schema files with `d1 execute`
  until a clean migration ledger has been established.
- The staging Worker has not been deployed. A direct Wrangler dry run omitted
  Python packages; using PyWrangler then failed during Windows package sync
  when the Pyodide virtual environment interpreter could not be found. No
  running staging API has been verified.
- Added a GitHub Actions workflow to build and deploy this isolated staging
  Worker on pushes to `main`. It requires a repository Actions secret named
  `CLOUDFLARE_API_TOKEN`.
- The Cloudflare account's Workers subdomain is `epaymenttracker.workers.dev`.
  Staging URLs must use `supralotto-cloudflare-staging.epaymenttracker.workers.dev`;
  `pagesph.workers.dev` is not this account's Workers subdomain.
- The Neon export and production secrets are not present in this workspace.
  Encrypted Google tokens require the same existing token-encryption key.
- Background mastery tasks and local-file backup/restore need Cloudflare
  specific operational handling before they can be considered production
  ready.
- The staged Worker has not been deployed or exercised against real app data.

## Next migration sequence

1. Push the prepared source to GitHub and add the Cloudflare API token as the
   repository Actions secret `CLOUDFLARE_API_TOKEN`; the Linux workflow can
   then build and deploy the staging Worker. Verify its health route.
2. Export Neon tables and import the data into staging D1, then verify row
   counts and key app flows.
3. Add the remaining staging-only secrets and confirm the application routes.
4. Only after validation, plan the production cutover and update the frontend
   API origin. Keep Render available for rollback until Cloudflare is stable.
