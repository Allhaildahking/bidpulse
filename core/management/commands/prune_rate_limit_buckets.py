from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from core.models import RateLimitBucket


class Command(BaseCommand):
    help = "Delete expired persistent authentication rate-limit buckets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--retention-hours",
            type=int,
            default=48,
            help="Retain buckets updated within this many hours (default: 48).",
        )

    def handle(self, *args, **options):
        hours = options["retention_hours"]
        if hours < 1:
            self.stderr.write("retention-hours must be at least 1")
            return
        cutoff = timezone.now() - timedelta(hours=hours)
        deleted, _ = RateLimitBucket.objects.filter(updated_at__lt=cutoff).delete()
        self.stdout.write(self.style.SUCCESS(f"Deleted {deleted} expired rate-limit records."))
