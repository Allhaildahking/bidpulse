# Brassfern application security audit

Audit baseline: 2026-12-26, Django application on the `main` branch.

## Findings and remediation

| Severity | Finding | Location | Remediation / status |
|---|---|---|---|
| High | Unsubscribe state change was exempt from CSRF checks. A cross-site form could disable a recipient's alerts if the signed capability URL was known. | `core/views.py` (unsubscribe view) | Removed the exemption; GET only renders confirmation and POST is CSRF-protected. Added regression coverage. |
| High | Privileged workflow dispatches could be selected on a non-main branch while exposing production database, SAM.gov or email secrets to the branch's workflow code. One ingestion workflow also ran on `feat/django-foundation`. | `.github/workflows/*.yml` (secret-bearing workflows) | Restricted every secret-bearing job to `refs/heads/main`, checked out trusted `main` code, removed the feature-branch ingestion trigger, and added least-privilege token permissions. |
| Medium | Session lifetime relied on Django's long default session age and did not explicitly end at browser close. | `bidpulse/settings.py` | Added a 12-hour rolling idle lifetime, browser-close expiry, HttpOnly and SameSite=Lax session cookies. |
| Medium | No explicit Content Security Policy or Permissions Policy was sent by the app. | `core/middleware.py`, `bidpulse/settings.py` | Added a restrictive CSP for the customer app, a narrowly relaxed inline-script policy for Django admin, and Permissions-Policy. Existing HSTS, HTTPS redirect, X-Frame-Options, nosniff and referrer policy retained. |
| Medium | Profile creation and filter additions can queue historical matching work and had no endpoint-specific throttling. | `core/middleware.py`, `bidpulse/settings.py` | Added persistent per-IP and per-account limits for profile creation and filter additions. |
| Low | Account deletion relied on internal request branching rather than explicitly rejecting non-POST methods. | `core/views.py` | Added `require_POST`; destructive action is now method-restricted. |
| Medium | The GitHub `main` branch is currently unprotected, so direct pushes or force-pushes can bypass PR review and required CI checks. | GitHub repository settings (not a source file) | Not changeable through the available GitHub connector. Enable branch protection/rulesets requiring a PR and the `Django checks / test` status, and block force-push/deletion. |\n| Low | Git ignore covered `.env` but not other environment-specific dotenv filenames. | `.gitignore` | Ignore `.env.*` while retaining the safe `.env.example`. |

## Controls reviewed

- Secrets/configuration: production Django secret, database URL, SAM.gov key and email-provider credentials are read from environment variables. The repository tree contains `.env.example`, not a committed live `.env`. No frontend bundle or source-map build exists in this Django-only repository. Secret-history scanning and provider-side secret rotation still require repository/provider security tooling and cannot be proven by a current-tree review alone.
- Authentication/passwords: Django's built-in PBKDF2 password hasher and configured password validators are in use; no plaintext or MD5 password storage was found. Login, signup and recovery have persistent throttling. Password reset invalidates other sessions through Django's password-derived session auth hash.
- Authorization/IDOR: customer workspace views require authentication. Profile reads and writes scope records to the authenticated owner; filter deletion is performed through the already-owned profile relation. Forms explicitly allow-list editable fields; user ownership is assigned server-side. Subscription plan/status and staff privileges are not customer-editable.
- CSRF: Django CSRF middleware is enabled. State-changing forms use POST and CSRF tokens. Unsubscribe now follows the same protection.
- Database: customer data is accessed through Django ORM querysets and model relations; no raw SQL string concatenation was identified in the reviewed application path. PostgreSQL RLS is not the current security boundary: the app uses a server-side Django database connection, not a browser-exposed Supabase/Firestore client. Keep database credentials server-side and restrict database network access.
- XSS/SSRF/uploads/webhooks/LLM: Django template autoescaping is used. The current codebase has no customer file-upload feature, LLM call, payment webhook, or general-purpose user-controlled URL fetcher to harden in this release. SAM.gov and email integrations call fixed provider endpoints.
- Headers: HTTPS redirect, HSTS, secure cookies, X-Frame-Options, nosniff and referrer policy were already configured for production; CSP and Permissions-Policy are now added.
- Supply chain: dependencies have bounded major-version ranges. CI now runs `pip-audit`; Dependabot is configured for Python and GitHub Actions updates. All workflows that receive production secrets are restricted to the trusted `main` ref; non-main manual dispatches are skipped. Smoke-test signing keys are generated ephemerally at runtime rather than stored as hardcoded workflow values.

## Remaining verification boundaries

This audit does not claim that secrets were never committed in earlier Git history, that external provider secrets are rotated, or that Render/GitHub account settings (branch protection, secret scanning, database network rules and secret values) are correct. Those require provider-side checks. No live customer records, email configuration, DNS, or provider secrets were changed.
