# BidPulse

BidPulse monitors SAM.gov solicitation and presolicitation notices, matches them against consultant-managed client profiles, and sends verified email alerts.

## Current status

The Django backend foundation, SAM.gov ingestion, matching engine, profile plan caps, and email alert pipeline are implemented on `feat/django-foundation`. This is **not production-ready**: the current URL configuration exposes Django Admin only; customer signup/dashboard/profile management, historical backfill, complete resumable polling, privacy controls, billing, and production deployment remain outstanding. See [the engineering audit](docs/ENGINEERING_AUDIT_2026-12-23.md).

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
   - `DATABASE_URL`: PostgreSQL connection URL. If omitted, local SQLite is used.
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

The command defaults to a one-day posted-date window and two pages to avoid exhausting low-quota keys. Use `--max-pages` deliberately for larger windows. Each request uses the official v2 endpoint, filters to solicitations and presolicitations, and records partial runs when the page cap is reached. CI mocks API responses; the separate live smoke workflow uses the GitHub `SAM_API_KEY` secret and fetches at most one record.

Run the combined scheduler cycle with `python manage.py bidpulse_cycle`. It checks SAM.gov every 30 minutes, while the Render cron should invoke it every 15 minutes. Pro/Agency users receive one urgent email per new daily match; Starter users receive a daily digest after 08:00 in their profile timezone. Email delivery stays pending until `RESEND_API_KEY` and `RESEND_FROM_EMAIL` are configured. `python manage.py process_alerts` can run alert scheduling and delivery separately.

## Approved schema

See [docs/APPROVED_SCHEMA.md](docs/APPROVED_SCHEMA.md) for the signed-off models, matching rules, alert idempotency contract, retention policy, and operational defaults.

## Security notes

- Never commit API keys, database credentials, Resend tokens, or production secret keys.
- Use environment variables or the deployment platform's secret manager.
- Production must use PostgreSQL and HTTPS.
- SAM.gov API keys must remain server-side; never expose them in browser code.
