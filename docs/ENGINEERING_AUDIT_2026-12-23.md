# BidPulse Engineering Audit

Audit date: 2026-12-23  
Audited branch: `feat/django-foundation`  
Pull request: [#1](https://github.com/Allhaildahking/bidpulse/pull/1)  
Release status: **blocked pending secrets, CI, and staging verification**

## What is now implemented

### Customer application
- Signup and login using Django authentication.
- Starter subscription and first profile creation on signup.
- Customer workspace dashboard with profile and match summaries.
- Client profile create, edit, archive, and ownership checks.
- Profile filter create/delete with model validation and matching re-evaluation.
- Account settings for account email, notification preference, and timezone.
- Account deletion removes the user's private profile/match/alert/subscription records while preserving shared SAM.gov notices.
- Password reset flow using Django's auth views and a Resend-backed email backend.
- Signed 24-hour email verification links. Alerts are not queued until the account email is verified.
- Signed unsubscribe links and one-click `List-Unsubscribe` headers.
- Secondary notification addresses are not accepted for delivery until a separate verification flow exists.

### Matching and historical processing
- Exact six-digit NAICS.
- Exact normalized agency matching.
- Case-insensitive phrase matching with word boundaries.
- Include-any and exclude-wins behavior.
- Inclusive deadline filters in the profile's timezone.
- Reject inactive, unsupported, invalid-deadline, and expired notices.
- Preserve Match history and re-evaluate stored matches after filter changes.
- Bounded per-profile historical backfill over 90 days, resumable by posted-date/primary-key cursor, with a maximum of 500 matches per profile.
- SAM.gov initial 90-day ingestion in bounded pages, a follow-up 90-day catch-up sweep, then overlapping two-day polling.
- SAM.gov page offset and date window are persisted between partial runs.
- Database lease prevents overlapping ingestion workers.

### Ingestion and email safety
- Official SAM.gov Opportunities Public API v2, solicitations and presolicitations.
- Idempotent notice upserts and material-change versions.
- API-key-safe upstream error handling.
- HTTPS SAM.gov-only links in alert emails.
- Resend idempotency, bounded retries, stale-send recovery, scheduled delivery checks, and redacted error logging.
- Starter daily digest after 08:00 local time; Pro/Agency urgent alerts.
- Verified-email requirement before queueing alerts.

### Security and operations
- Production requires PostgreSQL via `DATABASE_URL`; no production SQLite fallback.
- TLS required for database connections by default.
- HTTPS redirect, HSTS, secure cookies, and frame/content-type protections.
- Case-insensitive unique account email constraint.
- WhiteNoise static asset serving.
- Database-aware `/healthz/` endpoint.
- CI compiles Python, runs Django checks, verifies migration state, applies migrations, and runs tests.

## Connected infrastructure

### Neon
- Dedicated project: `BidPulse`
- Project ID: `holy-rain-70674033`
- Region: AWS Frankfurt (`eu-central-1`)
- PostgreSQL 17, database `bidpulse`
- Dedicated `bidpulse_app` role created with read/write access; CREATE on the public schema granted so Django can apply migrations.
- Project is on the Neon free plan; observed branch logical-size limit is 1 GiB. Usage-based limits and plan rules still apply.
- Database is still empty. No application migrations have been applied.

### Render
- Free web service created: [bidpulse-web dashboard](https://dashboard.render.com/web/srv-dcljkgrtqb8s73dq8nt0)
- URL: https://bidpulse-web.onrender.com
- Region: Frankfurt
- Branch: `feat/django-foundation`
- Auto-deploy disabled.
- Initial deployment attempt failed because required secret values were not configured. No running production application is available.
- Public configuration keys are set; the service still needs `DJANGO_SECRET_KEY` and `DATABASE_URL`. It also needs `SAM_API_KEY` for ingestion and Resend credentials for email.
- No paid Render cron job was created.

### Scheduled worker
- `.github/workflows/bidpulse-cycle.yml` is configured for a 15-minute schedule and manual dispatch.
- Scheduled workflows run from the repository's default branch; this workflow will not become recurring until the feature branch is merged to the default branch.
- Required GitHub Actions secrets: `DJANGO_SECRET_KEY`, `BIDPULSE_DATABASE_URL`, and `SAM_API_KEY`. The existing SAM.gov secret is already used by the live smoke workflow; the two BidPulse-specific secrets still need to be added.
- The worker applies migrations and runs `bidpulse_cycle`.

### Resend
- No verified sender domain exists in the connected Resend account.
- No Resend API key exists.
- No real customer email has been sent.
- A domain controlled by the owner must be verified before verification emails, password resets, or opportunity alerts can be tested.

## Validation status

- GitHub Actions run #209 passed on commit `8b2bd66`: Python compile, Django system checks, migration drift check, migrations, and **61 tests**.
- Earlier CI caught migration drift caused by custom User Meta options. The metadata was corrected and the later run passed.
- A documentation-only follow-up commit is awaiting its own CI run; no application-code changes were made after the successful #209 run.
- Live SAM.gov smoke test passed earlier (HTTP 200, one record fetched, valid noticeId). It proves API connectivity and response shape, not production database ingestion.
- Resend tests are mocked; no external email was sent.
- No real end-to-end test has run against the new Neon database.

## Remaining release blockers

1. Add `DJANGO_SECRET_KEY` and the Neon `bidpulse_app` `DATABASE_URL` to Render's environment settings. Add `SAM_API_KEY` there as well if Render will run ingestion directly.
2. Add GitHub Actions secrets `DJANGO_SECRET_KEY` and `BIDPULSE_DATABASE_URL`; confirm the existing `SAM_API_KEY` secret is present. Then manually dispatch the worker on the feature branch once the database is ready.
3. Verify a sender domain in Resend; create a sending-only API key; configure `RESEND_API_KEY` and `RESEND_FROM_EMAIL` in Render and the worker environment.
4. Run the first migration against Neon and verify all tables and indexes.
5. Complete a controlled staging SAM.gov 90-day load, catch-up sweep, profile backfill, alert delivery, unsubscribe, and password-reset tests.
6. Add monitoring/notifications for failed polling and email delivery, backup/restore drill, privacy policy and retention disclosure review.
7. Billing is not integrated. Starter is provisioned by default; Pro/Agency entitlements are currently data-model behavior only and cannot be purchased or managed by customers.

## Release decision

**Do not launch yet.** The customer-facing application and core matching/ingestion workflows now exist, but the latest CI result and real staging validation are still pending. Production secrets and email sender verification remain owner-controlled steps.

PR #1 remains a draft. `main` is untouched. The Render service exists but is not running a successful deployment.


## Follow-up audit: 2026-12-24

The live production database inspection identified two stale ingestion runs and two queued backfill rows for the same profile and date window. The feature-branch review found these corresponding recovery gaps:

- A worker terminated outside Python exception handling could leave an ingestion run in `running` indefinitely.
- Backfill queueing did not reuse an active run for an identical profile/date window.
- The pending-backfill worker did not reconcile duplicate active rows before processing.
- Partial ingestion updated `last_success_at`, conflating a checkpointed partial run with a fully completed polling window.

### Remediation committed on the feature branch

- Recover ingestion runs older than 30 minutes to `partial` when a new poll acquires the feed lease. The 30-minute threshold exceeds the command's maximum five-minute execution budget.
- Make backfill queueing idempotent per profile and date window under a profile row lock.
- Preserve duplicate backfill history but mark later duplicate active rows as `failed` with an explicit superseded reason before processing the oldest row.
- Update `last_success_at`, clear the failure count, and clear the last error only after a complete ingestion window. Partial runs retain the prior successful-poll timestamp.

### Remaining release risks

- No conditional database uniqueness constraint is added for active backfills because production already contains duplicate active rows; introducing that constraint before a separately planned data reconciliation would make migration unsafe.
- Backfill processing still needs a concurrency/lease design if multiple independent worker processes are ever allowed to run simultaneously. The current GitHub Actions workflow concurrency group serializes this repository's scheduled worker.
- Production data recovery is intentionally deferred to the next controlled worker execution. This code change does not modify existing production rows.
- Billing, verified email sender setup, operational alerting, backup/restore verification, privacy/retention policy, and full staging end-to-end validation remain release blockers.
