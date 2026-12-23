"""Bounded historical matching for new or changed client profiles."""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from core.matching import evaluate_and_sync_match
from core.models import ClientProfile, Match, Notice, ProfileBackfillRun


MAX_BACKFILL_DAYS = 90
MAX_MATCHES_PER_PROFILE = 500


@transaction.atomic
def queue_profile_backfill(profile, *, days=90):
    if days < 1 or days > MAX_BACKFILL_DAYS:
        raise ValueError(f"Backfill days must be between 1 and {MAX_BACKFILL_DAYS}.")
    posted_to = timezone.now().date()
    posted_from = posted_to - timedelta(days=days - 1)
    return ProfileBackfillRun.objects.create(
        profile=profile, posted_from=posted_from, posted_to=posted_to
    )


def run_profile_backfill(run, *, limit=MAX_MATCHES_PER_PROFILE, now=None):
    """Evaluate the newest stored notices; never create more than 500 matches/profile."""
    if not 1 <= limit <= MAX_MATCHES_PER_PROFILE:
        raise ValueError(f"limit must be between 1 and {MAX_MATCHES_PER_PROFILE}.")
    now = now or timezone.now()
    run = ProfileBackfillRun.objects.select_related("profile", "profile__user").get(pk=run.pk)
    if run.status in {ProfileBackfillRun.Status.SUCCEEDED, ProfileBackfillRun.Status.RUNNING}:
        return run

    profile = run.profile
    run.status = ProfileBackfillRun.Status.RUNNING
    run.started_at = now
    run.error_detail = ""
    run.save(update_fields=["status", "started_at", "error_detail"])

    existing_total = Match.objects.filter(profile=profile).count()
    remaining = max(0, limit - existing_total)
    notices = Notice.objects.filter(
        posted_date__gte=run.posted_from,
        posted_date__lte=run.posted_to,
    ).order_by("-posted_date", "-id")

    created = 0
    evaluated = 0
    try:
        for notice in notices.iterator(chunk_size=200):
            if remaining <= 0:
                break
            existing = Match.objects.filter(profile=profile, notice=notice).exists()
            match, result = evaluate_and_sync_match(profile, notice, now=now)
            evaluated += 1
            if result.matched and not existing and match:
                created += 1
                remaining -= 1

        run.records_evaluated = evaluated
        run.matches_created = created
        run.status = (
            ProfileBackfillRun.Status.PARTIAL
            if remaining == 0 and notices.count() > evaluated
            else ProfileBackfillRun.Status.SUCCEEDED
        )
        run.completed_at = timezone.now()
        run.save(update_fields=[
            "records_evaluated", "matches_created", "status", "completed_at"
        ])
        return run
    except Exception as exc:
        run.status = ProfileBackfillRun.Status.FAILED
        run.error_detail = f"Backfill failed ({type(exc).__name__})."
        run.completed_at = timezone.now()
        run.save(update_fields=["status", "error_detail", "completed_at"])
        raise
