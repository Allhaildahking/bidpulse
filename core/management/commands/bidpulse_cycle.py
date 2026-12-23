from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.alerts import process_alerts
from core.backfill import process_pending_backfills
from core.models import PollingState
from core.sam_gov import FEED_KEY, SamGovError, ingest_opportunities


class Command(BaseCommand):
    help = "Run one BidPulse cycle: poll SAM.gov when due, queue alerts, and deliver email."

    def add_arguments(self, parser):
        parser.add_argument("--force-poll", action="store_true")
        parser.add_argument("--posted-days", type=int, default=2)
        parser.add_argument("--max-pages", type=int, default=2)
        parser.add_argument("--alert-limit", type=int, default=50)

    def handle(self, *args, **options):
        now = timezone.now()
        state, _ = PollingState.objects.get_or_create(feed_key=FEED_KEY)
        due = options["force_poll"] or state.next_poll_at is None or state.next_poll_at <= now
        if due:
            if options["posted_days"] < 1 or options["posted_days"] > 7:
                self.stderr.write(self.style.ERROR("--posted-days must be between 1 and 7."))
                return
            # Finish a partially fetched window before advancing to a newer one.
            if state.next_offset and state.window_posted_from and state.window_posted_to:
                posted_from = state.window_posted_from
                posted_to = state.window_posted_to
            elif state.catchup_required or not state.initial_backfill_complete:
                posted_to = now.date()
                posted_from = posted_to - timedelta(days=89)
            else:
                posted_to = now.date()
                posted_from = posted_to - timedelta(days=options["posted_days"])
            try:
                run = ingest_opportunities(
                    posted_from, posted_to, max_pages=options["max_pages"]
                )
                self.stdout.write(
                    f"SAM.gov {run.status}: {run.records_seen} records, "
                    f"{run.notices_created} new, {run.notices_updated} updated."
                )
            except (SamGovError, ValueError) as exc:
                self.stderr.write(self.style.WARNING(f"SAM.gov poll failed: {exc}"))
        else:
            self.stdout.write("SAM.gov poll not due; next poll is scheduled.")

        backfills = process_pending_backfills(limit=20)
        self.stdout.write(
            f"Backfills: processed={backfills['processed']}, partial={backfills['partial']}, "
            f"succeeded={backfills['succeeded']}, failed={backfills['failed']}."
        )

        alerts = process_alerts(limit=options["alert_limit"])
        self.stdout.write(
            f"Alerts: {alerts['queued']['alerts_created']} created, "
            f"{alerts['queued']['items_added']} items; "
            f"email sent={alerts['delivery']['sent']}, "
            f"failed={alerts['delivery']['failed']}, "
            f"skipped={alerts['delivery']['skipped']}."
        )
