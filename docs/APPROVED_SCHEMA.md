# Brassfern Data Schema — Approved Baseline

Status: approved by project owner on 2026-12-22.

This document is the implementation contract for the first Django database layer. Do not change these rules without an explicit schema review.

## Core models

- **User**: Django authentication user, timezone (default `America/New_York`), notification email/preferences. No separate Account model.
- **Subscription**: one current subscription per user, with plan (`starter`, `pro`, `agency`), status, billing period and optional provider identifiers. Pricing is not hardcoded.
- **ClientProfile**: user-owned client profile, name, description, active/archive state and timestamps.
- **ProfileFilter**: typed rows for NAICS, agency, included keyword and excluded keyword. Store original and normalized values; prevent duplicate normalized values per profile and filter type.
- **Notice**: canonical latest SAM.gov notice, unique SAM.gov notice ID, solicitation number, title, agency, notice/base type, posted date, nullable response deadline, NAICS, active state, UI link, description URL, set-aside fields, raw latest payload, first/last seen timestamps and deadline validation state.
- **NoticeVersion**: immutable material snapshots with raw payload, normalized material fingerprint and observed timestamp. Unique per notice/fingerprint. Retain indefinitely.
- **Match**: unique profile/notice pair, match timestamps, evaluation timestamp and lifecycle status. Preserve historical rows; do not delete them when filters change.
- **Alert**: profile-scoped digest or urgent email, status, unique idempotency key, recipient snapshot, schedule/send timestamps, attempt count and last error.
- **AlertItem**: alert-to-match through table, unique alert/match pair.
- **IngestionRun**: global SAM.gov ingestion run, date range, page/record counters, status and error details.
- **ProfileBackfillRun**: profile-specific historical matching run, requested range, counters, status and error details.
- **PollingState**: per-feed last attempt/success, failure count and scheduling/lease state.

## Matching contract

1. Notice types are solicitations and presolicitations only.
2. Configured NAICS values match exactly.
3. Configured agencies match by normalized exact equality, never substring or partial matching.
4. Included keywords use case-insensitive phrase matching with word boundaries. If include phrases exist, at least one must match.
5. Excluded phrases override included phrases.
6. If a deadline range is configured, notices with missing deadlines do not match. Without a deadline filter, missing-deadline notices may match other configured criteria.
7. Expired notices do not create new matches.
8. Deadline earlier than posted date is flagged invalid and must not trigger alerts until verified.
9. Re-evaluate existing matches when filters change; mark non-matching history as `no_longer_matches` rather than deleting it.

## Alert contract

- Digest idempotency key: `digest:{profile_id}:{local_date}`.
- Urgent idempotency key: `urgent:{profile_id}:{match_id}`.
- Enforce a database unique constraint on `idempotency_key`.
- Enforce a unique constraint on (`alert_id`, `match_id`) in AlertItem.
- Create an alert and its AlertItem rows transactionally.
- Store recipient address snapshots so later account email changes do not rewrite delivery history.
- Delivery states: `pending`, `sending`, `sent`, `failed`, `cancelled`.

## Operational contract

- PostgreSQL; store timestamps in UTC.
- User timezone defaults to `America/New_York`; digest date is computed in the user's timezone.
- Plan profile limits: Starter 3, Pro 15, Agency 50. Enforce limits transactionally in application logic.
- Global ingestion is separate from profile-specific backfill.
- Preserve raw source payloads and material-change history indefinitely.
- API polling, retries and email delivery must be idempotent.
- No migrations or production deployment until model tests and migration checks pass.
