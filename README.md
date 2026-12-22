# BidPulse

BidPulse monitors SAM.gov solicitation and presolicitation notices, matches them against consultant-managed client profiles, and sends verified email alerts.

## Current status

The Django foundation and owner-approved data model are being built on the `feat/django-foundation` branch. This is not production-ready yet. Do not deploy until the initial migration, ingestion tests, matching tests, authentication, and email delivery have been reviewed.

## Stack

- Python 3.12
- Django 5.2
- PostgreSQL (SQLite is used only as a local development fallback)
- SAM.gov Opportunities Public API v2
- Resend for transactional email (to be integrated)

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
   - `DATABASE_URL`: PostgreSQL connection URL. If omitted, local SQLite is used.\n   - `SAM_API_KEY`: server-side SAM.gov Opportunities Public API key; never expose it to browser code.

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

## SAM.gov ingestion\n\nSet `SAM_API_KEY` in the server environment, then run:\n\n```bash\npython manage.py ingest_sam --posted-from 2026-12-01 --posted-to 2026-12-23 --limit 1000 --max-pages 2\n```\n\nThe command defaults to a one-day posted-date window and two pages to avoid exhausting low-quota keys. Use `--max-pages` deliberately for larger windows. Each request uses the official v2 endpoint, filters to solicitations and presolicitations, and records partial runs when the page cap is reached. No live API request is run by CI.\n\n## Approved schema

See [docs/APPROVED_SCHEMA.md](docs/APPROVED_SCHEMA.md) for the signed-off models, matching rules, alert idempotency contract, retention policy, and operational defaults.

## Security notes

- Never commit API keys, database credentials, Resend tokens, or production secret keys.
- Use environment variables or the deployment platform's secret manager.
- Production must use PostgreSQL and HTTPS.
- SAM.gov API keys must remain server-side; never expose them in browser code.
