# Brassfern application security audit

Audit baseline: 2026-12-26. Scope: the complete tracked Django application, templates, dependency manifest, and GitHub Actions workflows in the repository.

## Severity-ranked findings

| Severity | Finding | File and line | Risk and remediation |
|---|---|---|---|
| High | Privileged GitHub Actions workflows could execute code from a non-main branch while holding production database, SAM.gov, or email credentials. The ingestion workflow also ran on `feat/django-foundation`. | `.github/workflows/bidpulse-cycle.yml:28`; `.github/workflows/main.yml:11`; `.github/workflows/brassfern-email-smoke.yml:16`; `.github/workflows/bidpulse-profile-backfill.yml:22`; `.github/workflows/sam-resume-diagnostic.yml:15`; `.github/workflows/bidpulse-production-resume.yml:19` | A branch writer could exfiltrate production credentials. Every secret-bearing job now requires `refs/heads/main`, checks out trusted `main`, and the feature-branch ingestion trigger is removed. Diagnostic signing keys are generated at runtime. |
| Medium | The Resend `List-Unsubscribe-Post` header pointed to the browser confirmation endpoint, whose CSRF requirement prevents mailbox-provider one-click unsubscribe requests. | `core/alerts.py`; `core/views.py` | Added a dedicated RFC 8058 POST endpoint. It requires a valid signed 365-day token and the exact `List-Unsubscribe=One-Click` body; the human confirmation endpoint remains CSRF-protected. Regression tests cover both paths. |
| Medium | No explicit Content Security Policy or Permissions Policy was sent by the app. | `core/middleware.py:187`; `bidpulse/settings.py:39` | Added a restrictive production CSP for customer pages, a narrowly relaxed inline-script policy for Django admin, and Permissions-Policy. |
| Medium | Session lifetime relied on Django's default long session age and did not explicitly expire at browser close. | `bidpulse/settings.py:102` | Added a 12-hour rolling idle lifetime, browser-close expiry, HttpOnly and SameSite=Lax session cookies. |
| Medium | Profile creation and filter additions can queue historical matching work but had no endpoint-specific throttling. | `core/middleware.py:181-183`; `bidpulse/settings.py:143` | Added persistent per-IP and per-account limits for those POST actions. |
| Medium | GitHub `main` is not protected, so direct pushes or force-pushes can bypass PR review and required CI checks. | GitHub repository settings (not a source file) | Not changeable through the available GitHub connector. Enable a branch ruleset requiring PRs and the `Django checks / test` status, and block force-push/deletion. |
| Low | Account deletion did not explicitly reject non-POST methods. | `core/views.py:174-175` | Added `require_POST`. |
| Low | Git ignore covered `.env` but not environment-specific dotenv variants. | `.gitignore:5` | Ignore `.env.*` while retaining `.env.example`. |
| Low | Local development used a predictable fallback Django signing key when no environment key was supplied. | `bidpulse/settings.py:11-13` | Replaced the fixed fallback with a fresh random key generated at process startup; production still refuses to start without `DJANGO_SECRET_KEY`. |

## Controls verified

- **Secrets and configuration:** production Django secret, database URL, SAM.gov key, and email-provider credentials are loaded from environment variables. The tracked tree contains `.env.example`, not a live dotenv file. No browser bundle or source-map build exists in this Django-only repository. Static secret-pattern searches found no embedded provider keys. A full historical secret scan and provider-side rotation cannot be proven from the current tree.
- **Authentication and passwords:** Django's PBKDF2 password hasher and built-in password validators are used. No plaintext or MD5 password storage was found. Login, signup, password reset, verification, and recovery have persistent rate limits. Password reset invalidates other sessions through Django's password-derived session auth hash.
- **Authorization and IDOR:** customer workspace views require authentication. Profile reads and writes scope records to the authenticated owner; filter deletion is through the already-owned profile relation. ModelForms allow-list editable fields; user ownership is assigned server-side. Subscription plan/status and staff privileges are not customer-editable.
- **CSRF and sessions:** Django CSRF middleware is enabled. State-changing customer actions use POST and CSRF tokens. Human unsubscribe and email-verification flows keep CSRF-protected confirmation POSTs. The separate RFC 8058 one-click unsubscribe endpoint is deliberately CSRF-exempt because mailbox providers cannot supply browser tokens; it accepts only POST with a valid signed capability token and the exact `List-Unsubscribe=One-Click` body.
- **Database:** customer data is accessed through Django ORM querysets and model relations; no raw SQL string concatenation was identified. PostgreSQL RLS is not the current security boundary: the app uses a server-side Django/PostgreSQL connection, not a browser-exposed Supabase or Firestore client. Keep database credentials server-side and restrict database network access.
- **XSS, SSRF, uploads, webhooks, and LLMs:** Django template autoescaping is used; no `mark_safe` or `safe` template bypass was found. The codebase has no customer file-upload feature, LLM call, payment webhook, or general-purpose user-controlled URL fetcher. SAM.gov and email integrations call fixed provider endpoints.
- **Headers and CORS:** HTTPS redirect, HSTS, secure cookies, X-Frame-Options, nosniff, and referrer policy were already configured for production. CSP and Permissions-Policy are now added. No wildcard CORS configuration was found.
- **Supply chain:** CI runs `pip-audit`; the latest run reported no known vulnerabilities. Dependabot is configured for Python dependencies and GitHub Actions. Dependencies are bounded by major-version ranges.

## Verification

- 105 Django tests passed.
- Django system checks and migration checks passed.
- `pip-audit`: no known vulnerabilities found.
- TruffleHog v3.101.0 scanned 363 commits across all refs fetched from GitHub (including the archived deployment branch and feature/security branches), with `verified,unknown` results and live verification enabled. The scan exited successfully with zero findings.
- Render deployment for commit `bfacfc07cbf86082707a0a842b377ba5ca833679` reached `live`.
- Post-deploy Render health checks returned HTTP 200; no application error logs or 5xx request logs were present in the inspected post-deploy window.

## Remaining verification boundaries

The TruffleHog scan covered all commits reachable from the branches and tags fetched from GitHub. It cannot inspect unreachable/deleted Git objects no longer exposed by repository refs, or prove that external provider logs never received credentials. External provider secret rotation and Render/GitHub account settings (database network rules, secret values, and branch protection) still require separate verification. GitHub `main` branch protection remains disabled and should be enabled. No live customer records, email configuration, DNS, or provider secrets were changed.
