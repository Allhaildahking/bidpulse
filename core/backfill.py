"""Resumable historical matching for client profiles."""
from datetime import timedelta

from django.db import transaction
from django.db.models import Q, prefetch_related_objects
from django.utils import timezone

from core.matching import evaluate_and_sync_match, evaluate_profile_notice
from core.models import ClientProfile, Match, Notice, ProfileBackfillRun


MAX_BACKFILL_DAYS = 90
MAX_MATCHES_PER_PROFILE = 500
BACKFILL_BATCH_SIZE = 1000


@transaction.atomic
def queue_profile_backfill(profile, *, days=90):
    if days < 1 or days > MAX_BACKFILL_DAYS:
        raise ValueError(f"Backfill days must be between 1 and {MAX_BACKFILL_DAYS}.")
    posted_to = timezone.now().date()
    posted_from = posted_to - timedelta(days=days - 1)
    # Serialize queueing per profile and reuse an active run for this window.
    ClientProfile.objects.select_for_update().get(pk=profile.pk)
    existing = ProfileBackfillRun.objects.filter(
        profile=profile, posted_from=posted_from, posted_to=posted_to,
        status__in=[ProfileBackfillRun.Status.QUEUED, ProfileBackfillRun.Status.RUNNING, ProfileBackfillRun.Status.PARTIAL],
    ).order_by("created_at", "pk").first()
    if existing:
        return existing
    return ProfileBackfillRun.objects.create(
        profile=profile, posted_from=posted_from, posted_to=posted_to
    )


def run_profile_backfill(run, *, limit=MAX_MATCHES_PER_PROFILE, batch_size=BACKFILL_BATCH_SIZE, now=None):
    """Evaluate stored notices in bounded batches, resuming by posted date and primary key."""
    if not 1 <= limit <= MAX_MATCHES_PER_PROFILE:
        raise ValueError(f"limit must be between 1 and {MAX_MATCHES_PER_PROFILE}.")
    if not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000.")
    now = now or timezone.now()
    run = ProfileBackfillRun.objects.select_related("profile", "profile__user").get(pk=run.pk)
    if run.status == ProfileBackfillRun.Status.SUCCEEDED:
        return run

    profile = run.profile
    run.status = ProfileBackfillRun.Status.RUNNING
    run.started_at = now
    run.error_detail = ""
    run.save(update_fields=["status", "started_at", "error_detail"])

    try:
        total_matches = Match.objects.filter(profile=profile, status=Match.Status.ACTIVE).count()
        if total_matches >= limit:
            run.status = ProfileBackfillRun.Status.SUCCEEDED
            run.error_detail = f"Profile match cap reached ({limit}); no additional historical matches were created."
            run.completed_at = timezone.now()
            run.save(update_fields=["status", "error_detail", "completed_at"])
            return run

        notices = Notice.objects.filter(
            posted_date__gte=run.posted_from,
            posted_date__lte=run.posted_to,
        )
        # A NAICS filter is mandatory when set, so skip everything else in SQL.
        # Older matches are re-checked separately when filters change.
        naics = list(profile.filters.filter(filter_type="naics").values_list("value", flat=True))
        if naics:
            notices = notices.filter(naics_code__in=naics)
        if run.last_notice_posted_date and run.last_notice_pk:
            notices = notices.filter(
                Q(posted_date__lt=run.last_notice_posted_date)
                | Q(posted_date=run.last_notice_posted_date, pk__lt=run.last_notice_pk)
            )
        batch = list(notices.order_by("-posted_date", "-pk")[:batch_size])
        created = 0
        evaluated = 0
        total_matches = Match.objects.filter(profile=profile, status=Match.Status.ACTIVE).count()
        prefetch_related_objects([profile], "filters")
        existing = {
            match.notice_id: match
            for match in Match.objects.filter(profile=profile, notice__in=batch).only("notice_id", "status")
        }
        for notice in batch:
            existing_match = existing.get(notice.pk)
            evaluated += 1
            # Most notices do not match; do not query the database for those.
            if existing_match is None and not evaluate_profile_notice(profile, notice, now=now).matched:
                run.last_notice_posted_date = notice.posted_date
                run.last_notice_pk = notice.pk
                continue
            match, result = evaluate_and_sync_match(profile, notice, now=now, historical=True)
            if result.matched and match:
                if existing_match is None:
                    created += 1
                if existing_match is None or existing_match.status != Match.Status.ACTIVE:
                    # Count both new matches and reactivations against the active cap.
                    total_matches += 1
            run.last_notice_posted_date = notice.posted_date
            run.last_notice_pk = notice.pk
            if total_matches >= limit:
                break

        run.records_evaluated += evaluated
        run.matches_created += created
        total_after = total_matches
        has_more = False
        if batch and total_after < limit:
            has_more = notices.filter(
                Q(posted_date__lt=batch[-1].posted_date)
                | Q(posted_date=batch[-1].posted_date, pk__lt=batch[-1].pk)
            ).exists()
        run.status = ProfileBackfillRun.Status.PARTIAL if has_more and total_after < limit else ProfileBackfillRun.Status.SUCCEEDED
        if total_after >= limit:
            run.error_detail = f"Stopped at the approved cap of {limit} profile matches."
        run.completed_at = None if run.status == ProfileBackfillRun.Status.PARTIAL else timezone.now()
        run.save(update_fields=[
            "records_evaluated", "matches_created", "last_notice_posted_date",
            "last_notice_pk", "status", "error_detail", "completed_at",
        ])
        return run
    except Exception as exc:
        run.status = ProfileBackfillRun.Status.FAILED
        run.error_detail = f"Backfill failed ({type(exc).__name__})."
        run.completed_at = timezone.now()
        run.save(update_fields=["status", "error_detail", "completed_at"])
        raise


def process_pending_backfills(*, limit=20, now=None):
    """Recover stale workers and process a bounded number of queued/partial profiles."""
    now = now or timezone.now()
    stale_before = now - timedelta(minutes=30)
    ProfileBackfillRun.objects.filter(
        status=ProfileBackfillRun.Status.RUNNING, started_at__lt=stale_before
    ).update(status=ProfileBackfillRun.Status.PARTIAL, started_at=None)
    results = {"processed": 0, "partial": 0, "succeeded": 0, "failed": 0}
    active_runs = ProfileBackfillRun.objects.filter(
        status__in=[ProfileBackfillRun.Status.QUEUED, ProfileBackfillRun.Status.RUNNING, ProfileBackfillRun.Status.PARTIAL]
    ).order_by("created_at", "pk")
    seen_windows, duplicate_ids = set(), []
    for candidate in active_runs.only("id", "profile_id", "posted_from", "posted_to"):
        key = (candidate.profile_id, candidate.posted_from, candidate.posted_to)
        if key in seen_windows:
            duplicate_ids.append(candidate.pk)
        else:
            seen_windows.add(key)
    if duplicate_ids:
        ProfileBackfillRun.objects.filter(pk__in=duplicate_ids).update(
            status=ProfileBackfillRun.Status.SUPERSEDED, completed_at=now,
            error_detail="Superseded by an earlier active backfill for the same profile and date window.",
        )
    runs = ProfileBackfillRun.objects.filter(
        status__in=[ProfileBackfillRun.Status.QUEUED, ProfileBackfillRun.Status.PARTIAL]
    ).order_by("created_at", "pk")[:limit]
    for run in runs:
        try:
            result = run_profile_backfill(run, now=now)
        except Exception:
            results["failed"] += 1
            continue
        results["processed"] += 1
        results["partial" if result.status == ProfileBackfillRun.Status.PARTIAL else "succeeded"] += 1
    return results
