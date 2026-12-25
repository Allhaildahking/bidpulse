from django.core.management.base import BaseCommand
from core.alerts import process_alerts


class Command(BaseCommand):
    help = "Queue eligible daily/urgent alerts and deliver pending email alerts."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50)

    def handle(self, *args, **options):
        result = process_alerts(limit=options['limit'])
        self.stdout.write(
            f"Profiles checked: {result['queued']['profiles_checked']}; "
            f"alerts created: {result['queued']['alerts_created']}; "
            f"items added: {result['queued']['items_added']}; "
            f"emails sent: {result['delivery']['sent']}; "
            f"failed: {result['delivery']['failed']}; "
            f"skipped: {result['delivery']['skipped']}."
        )
