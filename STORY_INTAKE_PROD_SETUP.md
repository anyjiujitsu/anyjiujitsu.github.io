# ANYJJ — PROD Story intake rollout

This is an incremental update to the existing production Events Muse automation. It ports the DEV Story contract and adds a separate production intake gate. It does not replace any current site data, approval history, or schedules.

## 1. Upload the changed files
Extract this ZIP and upload its files to the matching repository paths on main in `anyjiujitsu/anyjiujitsu.github.io`. It contains the intake Worker, inbox normalizer, regression tests, and this guide. Leave events.csv, the import ledger, existing workflow files, manual admin, COMPS, and DEV untouched.

## 2. Deploy the PROD intake Worker
In Cloudflare Workers & Pages, open `anyjj-events-intake-prod` (not the DEV or trigger Worker). In Edit code, replace the entire worker.js with the supplied `cloudflare/events-intake/worker.js` (the separate TXT download is identical and intended for easier copying), then deploy.

Under Settings → Variables and secrets, add a **text** variable:
- `STORY_PUBLICATION_ENABLED` = `false`

A missing variable also defaults to disabled. Do not change existing secrets, bindings, active production automation/intake/competition flags, scheduler settings, or publisher settings. Verify the deployed version retains these. If using Wrangler later, keep the variable in sync rather than accidentally reopening or closing this gate.

## 3. Test before enabling live Story intake
Keep the Story publication route disabled in Muse and Cloudflare. Ping through the existing separate PROD connection. With a single expressly confirmed, genuine, date-verified Story candidate, use POST /v2/muse/approved/test. This stores private test evidence only; it never enqueues publishing.

Required Story contract:
- Top-level `environment: "prod"`, `schema_version: "2.0"`, `source: "instagram-story-via-muse"`.
- Existing approved-only envelope (run_date, generated_at, counts.approved, events).
- Frozen candidate_id `story:<lowercase Instagram handle>:<YYYY-MM-DD>:<slug>`.
- Matching organizer profile URL (https://www.instagram.com/<handle>/), instagram_handle, and media_type "story".
- Valid approved_at timestamp, approval_status "approved", and the existing event metadata.
- Actual *edited and approved* event_date_text, with four-digit year and a correct weekday/date pairing. Never use the frozen candidate ID's original date in place of the corrected date.
- Send Story deliveries separately from Instagram post/reel batches.

Expect HTTP 201 (or 200 for an identical replay), environment prod, mode test, stage received. Run GitHub Actions **EVENTS Muse inbox preview (PROD only)** with source=test. Inspect the sanitized artifact for the specific candidate, confirm normalization/corrected date and no public data modification. Existing test deliveries may also appear in the preview. Do not copy/replay the DEV FAA approval or other QA history into production automatically. Verify existing production Instagram and competition behavior remains unchanged.

## 4. Live test only after explicit approval
Once those checks pass, explicitly change `STORY_PUBLICATION_ENABLED` to the text value `true` and confirm deployment. Enable the PROD Story pathway in Muse only after this. Keep the DEV webhook available for independent on-demand testing. Send one genuine, unlisted production Story candidate through normal PROD REVIEW → explicit user approval (✓+). Use the actual approved endpoint and PROD credential. Never auto-approve or bulk migrate. Confirm delivery, publisher success, correct single event on the public site, and Muse publication: published / Completed.

This switch controls new Story intake; switching it back to false does not cancel already accepted/queued work. To pause further Story publication, disable the Muse Story route and close this gate, then inspect pending approved deliveries before any additional action. Do not disable other working production pathways.

## Validation
Local regression suite: 135 Python tests passed; 50 Node test-runner entries passed. Tests cover existing intake and publisher behavior, Story identity and profile validation, edited dates, test-only storage, closed-gate behavior, duplicate handling, recovery, status and queue consumers. Live production deployment and Muse integration remain to be verified.

No extra Instagram retrieval is added by this update. Story collection remains user-supplied screenshot ingestion. The nightly PROD discovery run, on-demand DEV testing, and manual entry system stay unchanged.
