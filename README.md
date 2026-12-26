# Brassfern

Brassfern is a procurement-intelligence platform for consultants and small contractors. It monitors SAM.gov solicitation and presolicitation notices, matches opportunities against saved client profiles, and delivers email alerts.

The GitHub repository and Django package retain their original technical identifiers (bidpulse) to avoid breaking deployment configuration. The customer-facing product name is Brassfern.

## Current release status

- The Django application is deployed at https://bidpulse-web.onrender.com.
- The production health endpoint is responding successfully.
- Customer signup, login, workspace, client profiles, matching, account settings, email verification, password recovery, and unsubscribe flows are implemented.
- PostgreSQL is the production database. The Render start command applies migrations before starting Gunicorn.
- Transactional email uses Sendliberty when SL_API_KEY and SL_FROM are configured; Resend remains an optional fallback.
- Automated tests cover the Django application, SAM.gov ingestion, matching, backfills, alerts, and Sendliberty's email backend.

This is an active release, not a claim that every operational feature is complete. SAM.gov historical ingestion remains subject to the provider's rate limits. Billing, expanded monitoring, and a real inbox delivery check remain release follow-ups.

## Stack

- Python 3.12
- Django 5.2
- PostgreSQL
- SAM.gov Opportunities Public API v2
- Sendliberty (Gmail OAuth) for transactional email; Resend is supported as an alternative
- GitHub Actions for bounded ingestion and scheduled processing
- Render for the web service

## Local setup

1. Create and activate a Python 3.12 virtual environment.
2. Install dependencies:

   pip install -r requirements.txt

3. Configure environment variables:

- DJANGO_SECRET_KEY: required outside local development.
- DJANGO_DEBUG: set to true only for local development.
- DJANGO_ALLOWED_HOSTS: comma-separated hostnames.
- DATABASE_URL: PostgreSQL connection URL. SQLite is used only when DJANGO_DEBUG=true.
- BRASSFERN_BASE_URL: preferred public HTTPS origin used in verification and unsubscribe links. BIDPULSE_BASE_URL remains supported as a compatibility fallback.
- SAM_API_KEY: SAM.gov API key. Keep it server-side.
- SL_API_KEY and SL_FROM: Sendliberty API key and connected sender address.
- Alternatively, RESEND_API_KEY and RESEND_FROM_EMAIL configure the Resend backend.

Never commit secrets or paste them into source files.

4. Apply migrations and create an administrator:

   python manage.py migrate
   python manage.py createsuperuser

5. Run checks and tests:

   python manage.py check
   python manage.py test

## SAM.gov ingestion

The ingestion worker uses the official SAM.gov Opportunities Public API v2 and limits results to solicitations and presolicitations. Historical loading is resumable and bounded; the cursor is preserved when SAM.gov returns a rate-limit response. The worker honors the provider's Retry-After value rather than forcing requests through a quota window.

Run a controlled local cycle with:

   python manage.py bidpulse_cycle

Production ingestion is managed by GitHub Actions. Do not reset the production cursor or run an unbounded backfill to work around provider limits.

## Email configuration

Sendliberty sends through a Gmail or Google Workspace account connected with Google's OAuth flow. No custom sending domain is required for this setup.

Configure these values in the Render web service and GitHub Actions repository secrets:

- SL_API_KEY
- SL_FROM

The connected Gmail account must be authorized in Sendliberty. Keep the API key private. Do not send test messages to customers without their consent; use an internal test inbox for delivery checks.

## Security and operations

- Keep SAM.gov, Sendliberty, database, and Django secrets in provider secret managers.
- Production must use PostgreSQL and HTTPS.
- The Render build collects static files; the start command applies migrations before Gunicorn starts.
- Email alerts require a verified customer email address.
- SAM.gov ingestion is quota-limited. Respect stored retry times and preserve ingestion state.
