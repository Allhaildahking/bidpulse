# BidPulse

BidPulse monitors SAM.gov solicitation and presolicitation notices, matches them against consultant-managed client profiles, and sends verified email alerts.

## Current status

The Django backend, customer signup/login, workspace dashboard, client profiles, matching filters, account settings, password recovery, email verification/unsubscribe, SAM.gov ingestion, resumable 90-day history loading, and Resend alert pipeline are implemented on `feat/django-foundation`. This remains **pre-release**: CI must pass on the latest head; production infrastructure and secrets are not connected; billing, operational monitoring, and a full staging delivery/restore test remain outstanding. See [the engineering audit](docs/ENGINEERING_AUDIT_2026-12-23.md).

## Stack

- Python 3.12
- Django 5.2
- PostgreSQL (SQLite is used only as a local development fallback)
- SAM.gov Opportunities Public API v2
- Resend for transactional email (integration implemented; verified sender and production credentials still required)

## Local setup

1. Create and activate a Python 3.12 virtual environment.
2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

3. Set environment variables:

   - `DJANGO_SECRET_KEY`: required for any non-local deployment.
   - `DJANGO_DEBUG`: set to `true` only for local development.
   - `DJANGO_ALLOWED_HOSTS`: comma-separated hostnames.
   - `DATABASE_URL`: PostgreSQL connection URL. If omitted, local SQLite is used only when `DJANGO_DEBUG=true`.
   - `BIDPULSE_BASE_URL`: public HTTPS origin used for email verification and unsubscribe links.
   - For the scheduled GitHub worker, add Actions secrets `DJANGO_SECRET_KEY`, `BIDPULSE_DATABASE_URL`, and `SAM_API_KEY`. Add `RESEND_API_KEY` and `RESEND_FROM_EMAIL` when email delivery is ready.
   - For the Render web service, configure `DJANGO_SECRET_KEY`, `DATABASE_URL`, `SAM_API_KEY`, `RESEND_API_KEY`, and `RESEND_FROM_EMAIL` in its secret environment settings. Never commit these values.
   - `SAM_API_KEY`: server-side SAM.gov Opportunities Public API key; never expose it to browser code.
   - `RESEND_API_KEY`: Resend sending-only API key.
   - `RESEND_FROM_EMAIL`: verified sender, for example `BidPulse <alerts@your-domain.com>`.

4. Generate and apply migrations:

   ```bash
   python manage.py makemigrations core
   python manage.py migrate
   python manage.py createsuperuser
   ```

5. Run checks and tests:

   ```bash
   python manage.py check
   python manage.py test
   ```

## SAM.gov ingestion

Set `SAM_API_KEY` in the server environment, then run:

```bash
python manage.py ingest_sam --posted-from 2026-12-01 --posted-to 2026-12-23 --limit 1000 --max-pages 2
```

The command defaults to a one-day posted-date window and two pages to avoid exhausting low-quota keys. The scheduled cycle first loads a 90-day window in resumable batches, performs a 90-day catch-up sweep, then switches to overlapping two-day polling. Partial windows retain their page offset. Each request uses the official v2 endpoint and filters to solicitations and presolicitations. CI mocks API responses; the separate live smoke workflow uses the GitHub `SAM_API_KEY` secret and fetches at most one record.

Run the combined scheduler cycle with `python manage.py bidpulse_cycle`. It checks SAM.gov every 30 minutes, while the included GitHub Actions worker is scheduled every 15 minutes. The schedule activates after this branch is merged into the repository's default branch; it can also be manually dispatched on the feature branch after the required Actions secrets are configured. The same cycle processes queued 90-day per-profile backfills in bounded batches (maximum 500 matches per profile). Pro/Agency users receive one urgent email per new daily match; Starter users receive a daily digest after 08:00 in their profile timezone. Email delivery stays pending until a sender domain is verified and `RESEND_API_KEY`, `RESEND_FROM_EMAIL`, and `BIDPULSE_BASE_URL` are configured. Customer email addresses must be verified before alerts are queued. Signed verification, password-reset, and one-click unsubscribe flows use Resend.

## Approved schema

See [docs/APPROVED_SCHEMA.md](docs/APPROVED_SCHEMA.md) for the signed-off models, matching rules, alert idempotency contract, retention policy, and operational defaults.

## Security notes

- Never commit API keys, database credentials, Resend tokens, or production secret keys.
- Use environment variables or the deployment platform's secret manager.
- Production must use PostgreSQL and HTTPS.
- Run `python manage.py collectstatic --noinput` during the Render build. The service start command applies migrations before starting Gunicorn.
- The Render service is configured with auto-deploy disabled until the required secrets are present and staging validation is complete.
- SAM.gov API keys must remain server-side; never expose them in browser code.
