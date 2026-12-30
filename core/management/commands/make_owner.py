from django.core.management.base import BaseCommand, CommandError

from core.models import User


class Command(BaseCommand):
    help = "Give one existing account access to the owner page."

    def add_arguments(self, parser):
        parser.add_argument("username")

    def handle(self, *args, **options):
        changed = User.objects.filter(
            username=options["username"], is_active=True
        ).update(is_staff=True)
        if not changed:
            raise CommandError("No active account has that exact username.")
        self.stdout.write("Owner access granted.")
