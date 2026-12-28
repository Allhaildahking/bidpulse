"""Import SAM.gov's public daily Contract Opportunities file.

The file is the base data source (90-day history and daily catch-up). It never
deletes or withdraws anything: a missing row means nothing.
"""
import csv
import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.backfill import MAX_MATCHES_PER_PROFILE
from core.matching import evaluate_profile_notice
from core.models import ClientProfile, Match, Notice, NoticeVersion, PollingState
from core.notice_data import (
    SUPPORTED_TYPES, canonical_type, fingerprint, materially_changed, parse_deadline,
)
from core.sam_gov import _safe_sam_url, keep_known_values

FEED_KEY = "sam_daily_csv"
ENCODING = "cp1252"
REQUIRED_COLUMNS = {
    "NoticeId", "Title", "Sol#", "Department/Ind.Agency", "Sub-Tier", "Office",
    "PostedDate", "Type", "BaseType", "SetASideCode", "SetASide",
    "ResponseDeadLine", "NaicsCode", "Active", "Link", "Description",
}
HISTORY_DAYS = 90
# The real file has over 70,000 rows.
MIN_FIRST_IMPORT_ROWS = 10_000
MAX_SKIPPED_SHARE = 0.05
LEASE = timedelta(minutes=10)
logger = logging.getLogger(__name__)


class SamCsvError(Exception):
    pass


def row_values(row):
    deadline = parse_deadline(row["ResponseDeadLine"])
    try:
        posted = parse_date(row["PostedDate"][:10])
    except ValueError:
        posted = None
    status = Notice.DeadlineStatus.VALID if deadline.expires else Notice.DeadlineStatus.MISSING
    if deadline.invalid or (deadline.expires and posted and deadline.expires.date() < posted):
        status = Notice.DeadlineStatus.INVALID
    agency = ".".join(
        part.strip() for part in (row["Department/Ind.Agency"], row["Sub-Tier"], row["Office"])
        if part.strip()
    )
    return {
        "sam_notice_id": row["NoticeId"].strip(),
        "solicitation_number": row["Sol#"].strip()[:128],
        "title": row["Title"].strip(),
        "agency_name": agency[:512],
        "notice_type": canonical_type(row["Type"]),
        "base_type": row["BaseType"].strip()[:64],
        "posted_date": posted,
        "response_deadline": deadline.expires,
        "urgent_deadline": deadline.urgent,
        "deadline_text": deadline.text,
        "deadline_status": status,
        "naics_code": row["NaicsCode"].strip()[:16],
        "is_active": row["Active"].strip().casefold() not in {"no", "false", "0"},
        "ui_link": _safe_sam_url(row["Link"]),
        "set_aside": row["SetASide"].strip()[:128],
        "set_aside_code": row["SetASideCode"].strip()[:32],
        "description": row["Description"].replace("\x00", "").strip(),
    }


def _version(notice, values):
    stored = {
        key: str(values[key]) if values[key] is not None else None
        for key in values if key != "description"
    }
    return NoticeVersion(
        notice=notice, fingerprint=fingerprint(values),
        material_data={"source": "daily_file"}, raw_payload=stored,
    )


def _match_batch(notices, profiles, counts, *, suppress, now):
    """Match changed notices with a fixed number of queries per batch."""
    existing = {
        (match.profile_id, match.notice_id): match
        for match in Match.objects.filter(notice__in=notices, profile__in=profiles)
    }
    new, changed = [], []
    for profile in profiles:
        for notice in notices:
            result = evaluate_profile_notice(profile, notice, now=now)
            match = existing.get((profile.pk, notice.pk))
            if result.matched:
                if match and match.status == Match.Status.ACTIVE:
                    continue
                if suppress and counts[profile.pk] >= MAX_MATCHES_PER_PROFILE:
                    continue
                counts[profile.pk] += 1
                if match:
                    match.status, match.matched_at = Match.Status.ACTIVE, now
                    match.alerts_suppressed = suppress
                    match.digest_only = False
                    changed.append(match)
                else:
                    new.append(Match(
                        profile=profile, notice=notice, matched_at=now,
                        last_evaluated_at=now, alerts_suppressed=suppress,
                    ))
            elif match and match.status == Match.Status.ACTIVE:
                match.status = {
                    "expired": Match.Status.EXPIRED,
                    "notice_inactive": Match.Status.WITHDRAWN,
                    "invalid_deadline": Match.Status.INVALID_NOTICE,
                }.get(result.reason, Match.Status.NO_LONGER_MATCHES)
                changed.append(match)
    Match.objects.bulk_create(new, ignore_conflicts=True)
    Match.objects.bulk_update(changed, ["status", "matched_at", "alerts_suppressed", "digest_only"])
    return len(new)


@transaction.atomic
def _apply_batch(rows, profiles, counts, stats, *, snapshot_at, since, suppress):
    now = timezone.now()
    existing = {
        notice.sam_notice_id: notice
        for notice in Notice.objects.select_for_update().filter(sam_notice_id__in=list(rows))
    }
    create, update, unchanged = [], [], []
    versions = []
    for notice_id, values in rows.items():
        notice = existing.get(notice_id)
        if notice is None:
            wanted = (
                values["notice_type"].casefold() in SUPPORTED_TYPES
                and values["posted_date"] and values["posted_date"] >= since
            )
            if wanted:
                create.append((Notice(**values, last_seen_at=now), values))
            continue
        if notice.api_seen_at and notice.api_seen_at >= snapshot_at:
            # The API copy is newer than this file. Only add what the API lacks.
            if not notice.description and values["description"]:
                notice.description = values["description"]
                update.append(notice)
            else:
                unchanged.append(notice.pk)
            continue
        # A blank in the file must not erase something already known.
        keep_known_values(values, notice)
        values["description"] = values["description"] or notice.description
        old = {key: getattr(notice, key) for key in values}
        changed = materially_changed(old, values)
        fill = any(values[key] and not old[key] for key in (
            "description", "agency_name", "naics_code", "deadline_text"))
        if not changed and not fill:
            unchanged.append(notice.pk)
            continue
        for key, value in values.items():
            setattr(notice, key, value)
        notice.last_seen_at = now
        update.append(notice)
        if changed:
            versions.append(_version(notice, values))
            stats["amended"] += 1

    created = Notice.objects.bulk_create([notice for notice, _ in create])
    versions += [_version(notice, values) for notice, (_, values) in zip(created, create)]
    for notice in update:
        notice.save()
    NoticeVersion.objects.bulk_create(versions, ignore_conflicts=True)
    if unchanged:
        Notice.objects.filter(pk__in=unchanged).update(last_seen_at=now)
    stats["created"] += len(created)
    stats["updated"] += len(update)
    stats["unchanged"] += len(unchanged)
    stats["matches"] += _match_batch(created + update, profiles, counts, suppress=suppress, now=now)


def import_file(path, *, snapshot_at, batch_size=500):
    """Stream the file into the database. Safe to re-run after any failure."""
    csv.field_size_limit(10_000_000)
    state, _ = PollingState.objects.get_or_create(feed_key=FEED_KEY)
    with transaction.atomic():
        state = PollingState.objects.select_for_update().get(pk=state.pk)
        now = timezone.now()
        if state.lease_expires_at and state.lease_expires_at > now:
            raise SamCsvError("A daily file import is already running.")
        state.last_attempt_at = now
        state.lease_expires_at = now + LEASE
        state.save(update_fields=["last_attempt_at", "lease_expires_at", "updated_at"])

    # Until one import has fully succeeded, everything counts as history.
    suppress = state.last_success_at is None
    since = timezone.now().date() - timedelta(days=HISTORY_DAYS - 1)
    profiles = list(
        ClientProfile.objects.filter(is_active=True, archived_at__isnull=True)
        .select_related("user").prefetch_related("filters")
    )
    counts = {profile.pk: 0 for profile in profiles}
    if suppress:
        for profile in profiles:
            counts[profile.pk] = profile.matches.filter(status=Match.Status.ACTIVE).count()
    stats = dict(rows=0, created=0, updated=0, amended=0, unchanged=0, matches=0, skipped=0)
    try:
        with open(path, encoding=ENCODING, errors="replace", newline="") as handle:
            reader = csv.DictReader(handle)
            missing = REQUIRED_COLUMNS - set(reader.fieldnames or [])
            if missing:
                raise SamCsvError(f"Daily file is missing columns: {', '.join(sorted(missing))}")

            def flush(batch):
                kwargs = dict(snapshot_at=snapshot_at, since=since, suppress=suppress)
                try:
                    _apply_batch(batch, profiles, counts, stats, **kwargs)
                except IntegrityError:
                    # The API inserted one of these notices meanwhile; read it again.
                    _apply_batch(batch, profiles, counts, stats, **kwargs)
                PollingState.objects.filter(pk=state.pk).update(
                    lease_expires_at=timezone.now() + LEASE)

            batch = {}
            for row in reader:
                stats["rows"] += 1
                if any(row.get(key) is None for key in REQUIRED_COLUMNS) or not all(
                    row[key].strip() for key in ("Title", "Type", "Active")
                ):
                    stats["skipped"] += 1  # truncated or malformed row
                    continue
                values = row_values(row)
                if not values["sam_notice_id"] or len(values["sam_notice_id"]) > 64:
                    stats["skipped"] += 1
                    continue
                batch[values["sam_notice_id"]] = values
                if len(batch) >= batch_size:
                    flush(batch)
                    batch = {}
            if batch:
                flush(batch)
        if not stats["rows"]:
            raise SamCsvError("Daily file has no rows.")
        if suppress and stats["rows"] < MIN_FIRST_IMPORT_ROWS:
            raise SamCsvError(f"Daily file looks incomplete: only {stats['rows']} rows.")
        if stats["skipped"] > stats["rows"] * MAX_SKIPPED_SHARE:
            raise SamCsvError(f"Daily file is damaged: {stats['skipped']} unusable rows.")
    except Exception as exc:
        state.failure_count += 1
        state.last_error = f"{type(exc).__name__}: {exc}"[:4000]
        state.lease_expires_at = None
        state.save(update_fields=["failure_count", "last_error", "lease_expires_at", "updated_at"])
        raise
    state.last_success_at = timezone.now()
    state.failure_count = 0
    state.last_error = ""
    state.lease_expires_at = None
    state.save(update_fields=[
        "last_success_at", "failure_count", "last_error", "lease_expires_at", "updated_at"])
    logger.info("sam_daily_file_imported %s", stats)
    return stats
