import math
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.alerts import process_alerts
from core.backfill import process_pending_backfills
from core.models import IngestionRun, PollingState
from core.sam_gov import DAILY_REQUEST_LIMIT, FEED_KEY, ingest_opportunities, requests_left
from core.support import notify_owners_of_problems


class Command(BaseCommand):
    help = "Run a bounded Brassfern cycle with optional ingestion-only diagnostics."

    def add_arguments(self, parser):
        parser.add_argument("--force-poll", action="store_true")
        parser.add_argument("--posted-days", type=int, default=2)
        parser.add_argument("--max-pages", type=int, default=3)
        parser.add_argument("--page-size", type=int, default=250)
        parser.add_argument("--max-seconds", type=int, default=240)
        parser.add_argument("--skip-backfills", action="store_true")
        parser.add_argument("--skip-alerts", action="store_true")
        parser.add_argument("--alert-limit", type=int, default=10)

    def handle(self, *args, **options):
        if not 1 <= options["posted_days"] <= 7:
            raise ValueError("--posted-days must be between 1 and 7.")
        if not 1 <= options["page_size"] <= 250:
            raise ValueError("--page-size must be between 1 and 250.")
        if not 30 <= options["max_seconds"] <= 300:
            raise ValueError("--max-seconds must be between 30 and 300.")

        now = timezone.now()
        state, _ = PollingState.objects.get_or_create(feed_key=FEED_KEY)
        due = options["force_poll"] or state.next_poll_at is None or state.next_poll_at <= now
        ingestion_error = None
        if due:
            # Resume a recent unfinished window before opening a newer one. History
            # comes from the daily file, so the API only looks at the last days.
            resuming = bool(
                state.window_posted_from and state.window_posted_to
                and state.window_posted_to >= now.date() - timedelta(days=1)
            )
            if resuming:
                posted_from, posted_to = state.window_posted_from, state.window_posted_to
                needed = 1
            else:
                posted_to = now.date()
                posted_from = posted_to - timedelta(days=options["posted_days"])
                # Only start a sweep we can finish, keeping one request for a retry.
                last_total = (
                    IngestionRun.objects.filter(feed_key=FEED_KEY, total_records_reported__gt=0)
                    .order_by("-started_at")
                    .values_list("total_records_reported", flat=True)
                    .first()
                )
                pages = math.ceil(last_total / options["page_size"]) if last_total else 3
                needed = min(pages + 1, DAILY_REQUEST_LIMIT)
            left = requests_left()
            if left < needed:
                due = False
                self.stdout.write(
                    f"SAM.gov poll skipped: {left} requests left today, {needed} needed."
                )
        if due:
            self.stdout.write(
                f"Ingestion starting: window={posted_from}..{posted_to}, "
                f"offset={state.next_offset}, page_size={options['page_size']}, "
                f"page_cap={options['max_pages']}, budget={options['max_seconds']}s."
            )
            try:
                run = ingest_opportunities(
                    posted_from, posted_to,
                    limit=options["page_size"],
                    max_pages=options["max_pages"],
                    max_seconds=options["max_seconds"],
                )
                self.stdout.write(
                    f"Ingestion {run.status}: pages={run.pages_fetched}, "
                    f"records={run.records_seen}, created={run.notices_created}, "
                    f"updated={run.notices_updated}."
                )
            except Exception as exc:
                # Ingestion and customer delivery are separate responsibilities.
                # Preserve the failure for a non-zero exit, but still process queued
                # backfills and alerts during transient SAM.gov/API failures.
                ingestion_error = exc
                self.stderr.write(self.style.WARNING(f"Ingestion stopped safely: {exc}"))
        elif not options["force_poll"] and state.next_poll_at and state.next_poll_at > now:
            self.stdout.write("SAM.gov poll not due; next poll is scheduled.")

        if options["skip_backfills"]:
            self.stdout.write("Backfills skipped by request.")
        else:
            backfills = process_pending_backfills(limit=2)
            self.stdout.write(
                f"Backfills: processed={backfills['processed']}, partial={backfills['partial']}, "
                f"succeeded={backfills['succeeded']}, failed={backfills['failed']}."
            )

        if options["skip_alerts"]:
            self.stdout.write("Alert queue and delivery skipped by request.")
        else:
            alerts = process_alerts(limit=options["alert_limit"])
            self.stdout.write(
                f"Alerts: {alerts['queued']['alerts_created']} created, "
                f"{alerts['queued']['items_added']} items; "
                f"email sent={alerts['delivery']['sent']}, "
                f"failed={alerts['delivery']['failed']}, "
                f"skipped={alerts['delivery']['skipped']}."
            )

        if not options["skip_alerts"]:
            self.stdout.write(f"Owner problem emails: {notify_owners_of_problems()}.")

        if ingestion_error is not None:
            raise CommandError(
                f"Cycle completed backfill/alert processing, but SAM.gov ingestion failed: {ingestion_error}"
            ) from ingestion_error
