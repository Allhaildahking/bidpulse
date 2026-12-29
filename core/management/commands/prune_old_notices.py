"""Delete old closed notices that no client profile ever matched.

Without this the free database only grows. A notice is kept if it was ever
matched, may still be open, or is recent enough for the 90-day backfill.
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from core.models import Match, Notice, NoticeVersion

# Longer than the 90-day import window, so a deleted notice is not re-created.
KEEP_POSTED_DAYS = 120
KEEP_AFTER_DEADLINE_DAYS = 30
# With no deadline and still marked active, assume it may be open for a year.
KEEP_UNDATED_ACTIVE_DAYS = 365
BATCH_SIZE = 500


def prunable_notices(now=None):
    now = now or timezone.now()
    today = now.date()
    closed = Q(response_deadline__lt=now - timedelta(days=KEEP_AFTER_DEADLINE_DAYS))
    undated = Q(response_deadline__isnull=True) & (
        Q(is_active=False) | Q(posted_date__lt=today - timedelta(days=KEEP_UNDATED_ACTIVE_DAYS))
    )
    return Notice.objects.filter(
        closed | undated, posted_date__lt=today - timedelta(days=KEEP_POSTED_DAYS)
    ).exclude(pk__in=Match.objects.values("notice_id"))


class Command(BaseCommand):
    help = "Delete old closed notices that no client profile matched."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Only count them.")

    def handle(self, *args, **options):
        if options["dry_run"]:
            self.stdout.write(f"would_delete={prunable_notices().count()}")
            return
        deleted = 0
        while True:
            with transaction.atomic():
                ids = list(
                    prunable_notices().select_for_update().order_by("pk")
                    .values_list("pk", flat=True)[:BATCH_SIZE]
                )
                if not ids:
                    break
                NoticeVersion.objects.filter(notice_id__in=ids).delete()
                Notice.objects.filter(pk__in=ids).delete()
            deleted += len(ids)
        self.stdout.write(f"deleted={deleted}")
