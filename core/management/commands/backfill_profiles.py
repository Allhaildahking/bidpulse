from django.core.management.base import BaseCommand, CommandError

from core.backfill import run_profile_backfill
from core.models import ProfileBackfillRun


class Command(BaseCommand):
    help = "Process queued or partial 90-day client-profile backfills."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=500)
        parser.add_argument("--run-id", type=int)

    def handle(self, *args, **options):
        if not 1 <= options["limit"] <= 500:
            raise CommandError("--limit must be between 1 and 500.")
        runs = ProfileBackfillRun.objects.filter(
            status__in=[ProfileBackfillRun.Status.QUEUED, ProfileBackfillRun.Status.PARTIAL]
        ).order_by("created_at")
        if options["run_id"]:
            runs = runs.filter(pk=options["run_id"])
        for run in runs[:100]:
            result = run_profile_backfill(run, limit=options["limit"])
            self.stdout.write(
                f"Backfill {result.pk}: {result.status}; "
                f"evaluated={result.records_evaluated}, matches={result.matches_created}."
            )
