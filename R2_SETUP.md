# ANY COMPS — Cloudflare R2 migration (2026-12-23)

This is a **changed-files-only patch** for the uploaded production snapshot
`767271eceb4751e4169f84c2386a17609f6c9123`. Overlay its paths on your repo.
Do not replace your existing CSVs, athletes.json, config.json, refresh-state.json,
catalog, splash, customization or CSS. None are in the patch.

## What stays the same

- Existing IBJJF scraper and all bracket, timing, result and medal calculations.
- Existing GitHub Actions workflow filename, force input, candidate input,
  refresh rate, and Cloudflare dispatch scheduler.
- Existing UI and 30-second public roster poll while COMPS is visible.
- EVENTS/GYMS, splash and catalog continue to publish via GitHub Pages.
- Initial R2 seed contains all currently published matches.

## What changes

`opens/live-data.json` is the shared backend selector. **Blank URL means legacy
GitHub mode.** A Worker HTTPS origin activates R2 for the Python workflow,
admin and public UI. Once active, R2 errors do NOT fall back to the frozen
repository copy. An already-open COMPS view retains its last good roster and
shows an unavailable-refresh message; on startup without live data it reports
unavailability and retries on the next visible poll.

- Each workflow restores the latest R2 snapshot before executing the scraper.
- A validated roster is written as an immutable content-addressed object;
  a small manifest (config, refresh state and roster key) is then updated
  atomically using the previous ETag. Failed scrapes or failed manifest writes
  leave the published snapshot unchanged.
- Metadata polls fetch the small manifest, not the full roster. Only a new
  roster key retrieves a new full dataset. Timestamp-only changes reuse the
  previous roster object; latest scrape timestamps are in refresh_state.
- All R2-mode PAUSE/RESUME/GET MATCHES work through the current serialized
  OPENS workflow. PAUSE waits for an in-flight scrape to finish. RESUME enables
  monitoring, then the admin requests a force refresh. The workflow's
  `queue: max` prevents a new scheduled run from canceling a pending manual run
  (up to GitHub's documented 100 pending jobs per group). The original
  due-time checks still skip unnecessary scrapes.
- There are no routine commits in R2 mode, including force, initial verified
  competition selection and monitoring state changes. Splash/catalog still commit.
- The Worker is read-only, with no secrets or public write endpoint. The R2
  bucket is private. GitHub uses bucket-scoped R2 credentials.
- The read-only bracket diagnostic workflow restores the live roster in R2 mode.
- The workflow can export an archival copy without triggering Pages deployment.

## 0. Stage safely

Prefer ANY DEV first, using a **different bucket, different Worker name, and
separate bucket-scoped credentials** from PROD. Use the DEV repository's own
latest data and keep its customization.js unchanged. The supplied patch is
based on PROD; inspect any DEV code differences before overlaying.

Production's uploaded config was paused. Confirm the actual repository remains
paused and no OPENS refresh is in progress. For cutover, avoid any manual
OPENS controls, and temporarily pause external scheduler dispatches if needed.
Never point two repositories/workflows at the same bucket.

## 1. Cloudflare: create private R2 storage

Cloudflare dashboard -> R2 Object Storage -> get started (if necessary) ->
Create bucket. Choose Standard storage. Suggested production bucket:
`anyjj-opens-live-prod`; DEV: `anyjj-opens-live-dev`.

R2 may require a payment method, and charges can apply above included usage.
Keep Public Development URL disabled. No public bucket access or CORS setting
on the bucket itself is needed: the Worker serves the public JSON.

In R2's API token management, create an **Object Read & Write** API token
restricted to the new bucket only. Copy the Account ID, Access Key ID and Secret
Access Key. These are not the existing GitHub PAT used by the scheduler.
Do NOT paste credentials into the repo, website, Worker source or chat.

## 2. GitHub: configure variables and secrets

Repository -> Settings -> Secrets and variables -> Actions.

Under Variables, create:
- `R2_ACCOUNT_ID`: Cloudflare account ID
- `R2_BUCKET`: exact bucket name

Under Secrets, create:
- `R2_ACCESS_KEY_ID`: R2 Access Key ID
- `R2_SECRET_ACCESS_KEY`: R2 Secret Access Key

Existing GitHub/Cloudflare scheduler PAT remains unchanged. It must allow
Actions dispatch and must not send force=true for scheduled runs; PAUSE only
blocks ordinary non-forced runs. Check this in the existing scheduler before
testing; its code was not included in the ZIP.

## 3. Cloudflare: deploy a new read-only Worker

Do NOT replace the existing anyjj-opens-scheduler Worker. Create a separate
Worker under Workers & Pages, e.g. `anyjj-opens-live` (DEV:
`anyjj-opens-live-dev`).

Dashboard route:
1. Create a Worker, using a simple Hello World template.
2. Edit its code; replace the template with the ENTIRE
   `cloudflare/opens-live/worker.js` file; deploy.
3. In the new Worker's Settings or Bindings, add an **R2 bucket binding**:
   variable name `OPENS_DATA`, bucket = the new private bucket. Deploy/confirm.
4. Ensure its workers.dev address is enabled. Copy the exact HTTPS origin
   (no path), e.g. `https://anyjj-opens-live.YOUR-SUBDOMAIN.workers.dev`.
   No custom domain is required. Before seeding, /manifest.json should return 404.

CLI alternative: edit bucket_name and name in `cloudflare/opens-live/wrangler.toml`;
from that directory, run `npx wrangler login`, then `npx wrangler deploy`.
Do not use this CLI method in addition to the dashboard if it would overwrite an
existing Worker of the same name.

## 4. Upload the patch with the selector still blank

Overlay the files at the repo root, preserving paths and hidden .github.
Commit and deploy once. Leave `opens/live-data.json` exactly as shipped:
```json
{"url": ""}
```
At this stage the site is still using GitHub files. Verify EVENTS/GYMS and COMPS
look normal. A paused scheduled workflow should skip.

## 5. Seed from the repository's current paused snapshot

GitHub -> Actions -> OPENS match refresh -> Run workflow (main).
Select mode `seed`, leave candidate/request_id blank, force unchecked.
This uploads the current validated athletes.json, config.json and refresh-state.json
to the private bucket without committing anything to GitHub. It refuses to
overwrite an existing manifest or seed when monitoring is enabled.

Wait for success, then visit the new Worker's /manifest.json URL. Confirm:
- schema = 1, config.enabled = false, and competitions are the expected set.
- roster_key is a rosters/...json path.
- fetch that roster_key at the same Worker origin; it should return the correct
  athletes list (the supplied production snapshot had 11,273 athlete rows).
- if a seed is already present, do not delete it blindly; inspect the bucket and
  verify provenance before changing anything.

## 6. Activate R2 (one final Pages deployment for configuration)

Edit ONLY the URL in `opens/live-data.json` to the actual Worker origin:
```json
{"url": "https://anyjj-opens-live.YOUR-SUBDOMAIN.workers.dev"}
```
Commit it. Wait for Pages to deploy. Reload public site and admin (including
already-open tabs). No R2 settings/secrets appear in public code.

While still paused, verify COMPS matches and admin configuration. Run an ordinary
refresh (mode refresh, force unchecked) and confirm it skips and makes no commit.
Then test PAUSE, RESUME, candidate GET MATCHES and a genuine force refresh in DEV
where you have a valid bracket set. A force run while paused is intentionally
allowed (existing behavior). For current production competitions already over,
don't assume a fresh scrape will still succeed.

## 7. Verify zero routine deployments

During a real DEV tracking test:
- OPENS match refresh -> Run workflow, mode refresh, force checked.
- Confirm the workflow log says R2 manifest published or no new data to publish.
- Confirm manifest refresh state changed (and roster key if match data changed).
- Watch the open COMPS browser tab; it should update on its next 30-second
  poll, with saved filters and match rendering retained.
- Confirm no new commit and no new Pages deployment from that workflow.
- Confirm an EVENTS/GYMS change or splash/catalog update still deploys normally.
- Confirm PAUSE changes R2 config without removing displayed results.
- Restore/enable the existing external scheduler; monitor scheduled runs.

The R2 transport deliberately does not change scrape duration or browser poll
interval. IBJJF results are visible after source update, successful scrape,
R2 publication and the next browser poll, not instantly at match conclusion.

## 8. Backup / rollback

While R2 mode is active, use OPENS match refresh -> mode `export`.
It downloads the latest validated R2 snapshot and attaches the three JSON files
as the `opens-live-snapshot` workflow artifact (7-day retention). Download
locally at the end of a comp and retain a copy. No Pages deployment is triggered.

To rollback safely, pause monitoring in R2 mode and wait for outstanding runs;
temporarily stop the external scheduler. Export the paused latest snapshot.
Commit the three exported files into `opens/` AND blank the URL in
`opens/live-data.json` in the SAME commit. Wait for Pages deployment and reload
the browser/admin. The legacy backend is now authoritative again. Resume only
after confirming the data is correct. If R2 is inaccessible, do not silently
switch to the old repository snapshot: recover a known latest export first.
Keep the bucket for recovery; to reactivate after rollback, seed a new empty
bucket from the latest paused GitHub snapshot rather than overwriting the old one.

## Usage and limits

The Worker uses one request per visible browser poll, plus one request for each
changed roster. At 30 seconds, a continuously open tab makes about 1,200 manifest
requests during a 10-hour competition; approximately 80 such viewers can use
about 96,000 Worker requests before roster reads, admin calls and scheduler use.
Free Workers requests are subject to a per-day account limit (currently
100,000/day). R2 Standard includes 10GB storage, 1M Class A and 10M Class B
operations/month, subject to Cloudflare's current pricing. An old roster
cleanup retains the active roster, five most recent roster objects and objects
less than one hour old. Do not configure lifecycle deletion of the live prefix
in a way that deletes the currently published roster while monitoring is paused.
Monitor actual account usage; this is designed to fit free-tier use, not a
guarantee of zero charges. If audience growth requires it, consider increased
poll intervals, visibility-aware backoff or a custom-domain caching design.

## Offline verification and limits

Run:
```sh
python -m unittest discover -s tests -v
node tests/live_data_js.mjs
```
For optional full browser test with Playwright installed:
```sh
python tests/browser_live_data.py
```
Or set CHROMIUM_PATH to a working Chromium executable. The test uses fake R2 and
GitHub endpoints, not real credentials. The current workspace lacked a working
Chromium binary, so the full browser and real Cloudflare/GitHub workflow tests
remain to be performed. The mock S3 unit tests and Node Worker/client tests
passed. No real Cloudflare account, production repository or website was changed.

References:
- https://developers.cloudflare.com/r2/get-started/
- https://developers.cloudflare.com/r2/examples/aws/boto3/
- https://developers.cloudflare.com/r2/api/s3/conditional-operations/
- https://developers.cloudflare.com/r2/api/workers/workers-api-reference/
- https://developers.cloudflare.com/r2/pricing/
- https://developers.cloudflare.com/workers/platform/pricing/
- https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency
