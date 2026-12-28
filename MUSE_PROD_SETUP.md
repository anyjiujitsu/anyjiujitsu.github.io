# ANY EVENTS — production rollout (staged, disabled)
December 28, 2026

## 1. Add the code only
Target: https://github.com/anyjiujitsu/anyjiujitsu.github.io (main). Extract the changed-files ZIP and merge its files into the repository root, preserving hidden .github paths. This is an additive initial install. Do not replace the repository with the ZIP. Do not upload this to DEV. The initial import ledger is empty; never overwrite it after production begins. There is no copied QA approval, candidate, delivery, or exclusion history.

Leave the existing events.csv, directory.csv, admin/, assets/, opens/, COMPS workflows and worker unchanged. Code upload may cause the usual Pages build; it does not publish new events or activate automation. Continue manual event entry throughout setup. The manual admin reads the current CSV and includes its SHA when writing; the automated publisher checks current main and pushes only fast-forward. If they contend, refresh/retry the failed operation instead of force-pushing.

## 2. Prepare private PROD Cloudflare resources
Create new, isolated resources (not the existing DEV or COMPS resources):
- R2 bucket: anyjj-events-inbox-prod (private; no public access).
- Queue: anyjj-events-publish-prod.
- Dead-letter queue: anyjj-events-publish-prod-dlq.
- Workers: anyjj-events-intake-prod and anyjj-events-trigger-prod, from their corresponding cloudflare/ directories. The included wrangler.toml files describe the required bindings/settings; deploy via Wrangler or configure the equivalent values in the dashboard.
- Both Workers bind EVENTS_INBOX to the new private bucket and EVENTS_TRIGGER_QUEUE to the new main queue.
- The trigger Worker consumes that main queue; batch size 10, batch timeout 60 seconds, max concurrency 1, max retries 5, DLQ as named above. No HTTP or cron trigger on this worker. No R2 event notifications are necessary: intake directly produces the notification after successful durable storage.
- Intake Worker has workers.dev enabled at https://anyjj-events-intake-prod.anynejiujitsu.workers.dev. Confirm that URL after deployment; if your account's actual subdomain differs, update HOST in worker.js before testing.
- Intake Worker runtime secret MUSE_WEBHOOK_TOKEN: new random 64-character lowercase hexadecimal token (e.g. generated locally with openssl rand -hex 32). Never reuse the DEV token, commit it, or paste it into chat. Associate it only with Muse's secure PROD credential.
- Trigger Worker runtime secret EVENTS_ACTIONS_TOKEN: dedicated GitHub token scoped to the PROD repository with Actions read/write for dispatch and verification; not a contents-write token. Never reuse a DEV credential.
- Intake variables: EVENTS_PROD_INTAKE_ENABLED=false, EVENTS_AUTOMATION_ENABLED=false, COMPETITION_PUBLICATION_ENABLED=false.
- Trigger variable: EVENTS_AUTOMATION_ENABLED=false.
Do not turn any of these on yet.

## 3. Configure PROD repository Settings → Secrets and variables → Actions
Repository VARIABLES (not Secrets):
- EVENTS_R2_ACCOUNT_ID = your Cloudflare account ID
- EVENTS_ARCHIVE_ENABLED = false (will become true at activation)
- EVENTS_PROD_PUBLISH_ENABLED = false
- EVENTS_DISCOVERY_DAILY = false
- EVENTS_IBJJF_DISCOVERY_DAILY = false

Repository SECRETS:
- EVENTS_R2_ACCESS_KEY_ID and EVENTS_R2_SECRET_ACCESS_KEY: R2 credentials restricted to the PROD inbox bucket, object read only.
- EVENTS_R2_ARCHIVE_ACCESS_KEY_ID and EVENTS_R2_ARCHIVE_SECRET_ACCESS_KEY: separate object read/write credentials restricted to the PROD inbox bucket, used to archive/retire deliveries and write the discovery snapshots.
- EVENTS_GITHUB_PUBLISH_TOKEN: dedicated PROD-repo-scoped token with contents read/write for CSV + ledger commits that trigger Pages. Use a separate Actions dispatch credential above.

No QA variables, buckets, secrets or existing COMPS configuration need to be altered.

## 4. Prove transport and validation before enabling writes
Use the new PROD credential only. All routes have the base https://anyjj-events-intake-prod.anynejiujitsu.workers.dev and Authorization: Bearer [secure PROD token].
- POST /v2/ping: expect 200 and environment prod; unauthenticated request must be rejected.
- POST /v2/muse/approved/test: use the tested Instagram schema_version "2.0", source "instagram-via-muse", approved-only batch. Add top-level environment "prod" to all PROD Instagram envelopes. This is a new transport safety field; normalization removes it before storing the established v2 payload. Wrong/missing environment rejects the request. Test output is isolated under test/approved/v2/, never enters the actual publisher or queue.
- Run GitHub Actions EVENTS Muse inbox preview (PROD only) with source=test. Verify a genuine event preview against PROD directory/list, with no CSV changes.
- Run EVENTS Competition feed (PROD only) and EVENTS IBJJF discovery feed (PROD only) manually (workflow_dispatch). Each writes only its private snapshot to PROD R2, not the event list. Check run summary and GET /v2/muse/competitions/feed and /v2/muse/competitions/ibjjf/feed (HTTP 200, environment prod, source and freshness correct). A valid IBJJF empty feed is acceptable. The initial PROD seen list is header-only; existing events are filtered by PROD's actual events.csv. 
- POST /v2/muse/competitions/validate for one genuine eligible competition, existing v1 contract with environment "prod", candidate_id, listing_url, revision, category, approval_status "preview", fields; expect stored=false, queued=false. Use the live feed's source and fields. No invented real approval.
- POST to either actual approved route with valid auth while gate disabled: expect 503 production_intake_disabled, no real inbox or queue write. Do not proceed with unexpected response.
- Run EVENTS Muse inbox publisher (PROD only), mode=plan. No commit, CSV changes or queue. It should find an empty approved inbox before activation.

## 5. Connect Muse PROD transport only (no bulk import or submission)
Keep QA mapped to its existing DEV endpoints and credential. Keep PROD initially empty and use explicit environment-scoped candidate IDs, verdicts, schedules, delivery and recovery histories. No copying QA ledger/decisions; cross-environment retry/recovery must fail. Do not connect the twice-daily Instagram scan; retain the single 1 AM Eastern job. Leave its routing to QA until the first PROD test passes. Set routes:
- Instagram approval: POST /v2/muse/approved, existing schema 2.0 + environment "prod".
- Competition approval: POST /v2/muse/competitions/approved, existing schema 1.0 + environment "prod", sources smoothcomp/ibjjf.
- Publication confirmation for both: GET /v2/muse/approved/status?delivery_id=...&candidate_id=... (URL encode each value); accept only environment prod; preserve the existing pending/held/failed/published/already_published semantics, explicit recovery_of on reapproval.
- Competition discovery as in step 4; separate source flags. Comp/Tournament naming, optional organizer Instagram profile, hosted location handling and cross-source duplicate rules match QA.
- STORY source stays QA-only for backend publication until its profile-URL + persistent-candidate-ID contract is implemented and tested. Do not disguise a story as an Instagram post.
- SCHEDULED remains planning/manual confirmation only; this package does not send Instagram posts.

## 6. Controlled activation — only after user confirms the validation
1. Turn PROD repository EVENTS_ARCHIVE_ENABLED and EVENTS_PROD_PUBLISH_ENABLED to true. No publishing without both. 
2. Enable EVENTS_AUTOMATION_ENABLED on the trigger and intake Workers. Confirm binding and queue consumer. Set intake EVENTS_PROD_INTAKE_ENABLED=true only after prerequisite tests. Enable COMPETITION_PUBLICATION_ENABLED=true only when ready for competition approvals.
3. Explicitly approve ONE genuine previously unlisted event in Muse PROD via ✓+; no auto-replay of QA records, no synthetic live events. Verify HTTP 201 (or idempotent 200), queue dispatch, Actions publish and Pages deployment, exact new row on https://anyjiujitsu.github.io/, then confirmation in Muse PROD and move to Completed. Check no duplicate on replay (only using safe identical retry). Verify archive and status receipt in private R2. If held, correct through normal REVIEW and explicitly reapprove; never bypass a hold.
4. Verify another manual admin entry still works normally. When a genuine eligible competition is available, repeat end-to-end for that source. Live IBJJF publication remains unproven until a genuine candidate is available.
5. With user approval, enable PROD repository VARIABLES EVENTS_DISCOVERY_DAILY=true (04:17 UTC) and EVENTS_IBJJF_DISCOVERY_DAILY=true (04:25 UTC). Keep the existing 1 AM Eastern Muse job, route new daily discovery to PROD, use separate feeds, and compare generated_at with each expected refresh. No change to the original competition tracking scheduler. DEV automation can stay in QA or be retired independently after cutover. Check automatic trigger timing the following morning; GitHub schedules were late on Dec 28, and this package intentionally does not redesign scheduling.

## Stop / rollback
First disable intake EVENTS_PROD_INTAKE_ENABLED, competition publication and automation, then disable trigger automation and repository EVENTS_PROD_PUBLISH_ENABLED. Disable both daily refresh flags if desired, disconnect Muse PROD (no fallback to QA), and preserve the bucket/queue/ledger and pending evidence. In-flight publishing may have already committed; verify status and history, and never blindly replay or delete the ledger. Manual admin and the existing public site need not roll back.

## Verification before delivery
- Compared all 68 baseline PROD files byte-for-byte: zero modified.
- Offline suite: 126 Python tests, 45 Node test-runner entries (including 8 queue-consumer scenarios and existing live-data tests), all passed.
- Replayed Dec 27 source captures against PROD event/directory data as of Dec 28: Smoothcomp 23 regional (19 existing, 1 candidate, 3 possible); IBJJF 0 regional with verified US coverage (85 future, 77 published, 51 verified US, 0 unresolved). These are snapshot results, not a new live discovery.
- No live PROD resources created, deployment performed, credentials set, approvals submitted, or event rows changed during preparation. Real PROD connection and unattended timing remain to be verified.
