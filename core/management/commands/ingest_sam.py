from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.sam_gov import SamGovError, ingest_opportunities


class Command(BaseCommand):
    help = "Ingest SAM.gov solicitation and presolicitation notices."

    def add_arguments(self, parser):
        parser.add_argument("--posted-from", type=lambda v: __import__("datetime").date.fromisoformat(v))
        parser.add_argument("--posted-to", type=lambda v: __import__("datetime").date.fromisoformat(v))
        parser.add_argument("--limit", type=int, default=1000)
        parser.add_argument("--max-pages", type=int, default=2)

    def handle(self, *args, **options):
        posted_to = options["posted_to"] or timezone.now().date()
        posted_from = options["posted_from"] or posted_to - timedelta(days=1)
        try:
            run = ingest_opportunities(posted_from, posted_to, limit=options["limit"], max_pages=options["max_pages"])
        except (SamGovError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"Ingestion {run.status}: {run.records_seen} records, {run.notices_created} created, "
            f"{run.notices_updated} updated, {run.pages_fetched} pages."
        ))
