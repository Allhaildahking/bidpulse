# BidPulse Engineering Audit

Audit date: 2026-12-23  
Audited branch: `feat/django-foundation`  
Pull request: [#1](https://github.com/Allhaildahking/bidpulse/pull/1)  
Status: **not production-ready**

This audit covers the repository implementation and the connected Neon project state. It does not claim a live application deployment, real customer email delivery, or a production database migration.

## Verified infrastructure state

- A dedicated Neon project named `BidPulse` exists in AWS `eu-central-1`, PostgreSQL 17.
- The project has a `main` branch and a `bidpulse` database.
- The database is currently empty: no application tables or migrations have been applied.
- The Neon organization is on its free plan. The project reports a 1 GiB branch logical-size limit and six-hour point-in-time history retention. Usage was zero immediately after creation; this is not a promise of unlimited free usage.
- No BidPulse Render service/cron job is provisioned.
- The connected Resend account has no verified sending domain or sending API key.
- The existing GitHub SAM.gov smoke test succeeded previously, but it verifies API access and response shape only, not a full production ingestion run.

## Changes made during this audit

1. **Production database fail-fast:** non-debug settings now require `DATABASE_URL`. Production no longer silently falls back to SQLite, which is unsafe on an ephemeral application filesystem.
2. **Database TLS default:** SSL is required by default outside local development; an explicit `DATABASE_SSL_REQUIRE` override remains available.
3. **HTTPS hardening:** production redirects to HTTPS and enables HSTS, with secure cookies and the existing proxy SSL handling.
4. **Plan limits:** profile creation now checks the user's current Starter/Pro/Agency entitlement while locking the user row, preventing concurrent ordinary saves from exceeding 3/15/50 unarchived profiles. Archiving frees a slot.
5. **Model validation:** user timezone values and saved profile filters are validated on save. Previously Django's `save()` did not automatically call `clean()`.
6. **SAM.gov key hygiene:** network error messages no longer persist request URL text that could contain the API key; upstream error response bodies are not copied into logs.
7. **Outbound-link validation:** notice links are accepted for email only when they use HTTPS on a SAM.gov domain; unsafe or malformed links are discarded/fallback to SAM.gov search.
8. **Alert delivery safeguards:** future-scheduled alerts are not delivered early, invalid batch limits are rejected, and arbitrary exception text is not written into alert records.
9. Added regression tests for these cases and for overlapping ingestion leases.

## Findings still blocking production

### P1 — Customer-facing application is not built

The URL configuration exposes only Django Admin. There is no customer signup/login flow, consultant dashboard, client-profile CRUD, search/results UI, account preferences page, or customer-facing authentication/API layer. The current repository is a backend foundation, not a usable SaaS product.

### P1 — Historical backfill is not implemented

A `ProfileBackfillRun` model exists, but there is no backfill command/service. New profiles and newly added filters do not discover already-ingested notices: filter signals only re-evaluate existing `Match` rows. A real backfill must scan stored notices and create missing matches, with progress, retries, and the approved 90-day/500-match limits.

### P1 — Polling can leave older notices undiscovered

The scheduled cycle polls a rolling two-day window with a default cap of two pages (up to 2,000 records per cycle). It does not persist a resumable page cursor for a partial result. If more records exist in that window, later cycles start again from the same beginning and can repeatedly see the same first pages. The system therefore cannot claim complete coverage under high-volume windows. The new lease prevents overlapping cycles, but does not solve incomplete pagination.

### P1 — Production database is not connected

The Neon database exists but is empty. The application has no production `DATABASE_URL`, migrations have not been applied to Neon, and no Render web service exists. Do not point production traffic at it until the app service and secrets are configured and a migration/health-check run succeeds.

### P1 — Email sending is not activated

The Resend integration is implemented, but there is no verified sender domain or sending API key. No customer email has been sent. Verify a domain you control, create a sending-only key, configure the production secrets, and test delivery to an owned mailbox before enabling alerts.

### P1 — Unsubscribe and privacy controls are missing

There is an email-notification boolean in the user model, but no customer settings or one-click unsubscribe flow. Before sending commercial alerts, implement accessible preference/unsubscribe controls and appropriate privacy, retention, and account-deletion behavior. Raw SAM.gov payloads and notice versions are retained indefinitely by design; document this clearly and review it against the eventual privacy policy.

## Additional engineering risks

- `ProfileBackfillRun` is currently unused.
- Plan limits are enforced on ordinary model saves; code paths using `bulk_create` or direct SQL can bypass this application-level check. Do not use those paths for customer profile creation.
- Subscription plan/status fields exist, but there is no billing provider integration or verified entitlement lifecycle. Plans are not yet customer-purchasable.
- Existing filter-change signals re-evaluate prior matches but do not create matches against all historical notices; the backfill service must close this gap.
- SAM.gov ingestion is per-notice transactional and evaluates active profiles during each upsert. This is acceptable for a small MVP but will need batching/query optimization as profile and notice volume grows.
- Monitoring, alerting on failed ingestion/email, backup/restore drills, and operational runbooks are not yet in place.
- CI uses mocked SAM.gov and Resend requests. A staging PostgreSQL integration test and controlled end-to-end delivery test remain necessary.

## Recommended order of work

1. Implement customer authentication, account settings, and profile dashboard/API.
2. Build resumable historical backfill and robust incremental pagination.
3. Add unsubscribe/preferences and privacy/account-deletion controls.
4. Provision the Render web service and scheduled job; inject secrets without committing them.
5. Run migrations against the dedicated Neon database and verify health, backups, and restore.
6. Verify Resend sender domain and test delivery to an owned mailbox.
7. Run a controlled staging ingestion/backfill, then review logs and duplicate behavior.
8. Only then consider making PR #1 ready for review and merging.

## Release decision

**Hold release.** The repository foundation is materially stronger after this audit, but the missing customer-facing product, backfill, complete polling, database connection, and email activation are real blockers. PR #1 remains a draft; `main` is untouched and nothing has been deployed.
