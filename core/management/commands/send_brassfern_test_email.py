"""Send one delivery smoke-test message to the configured Brassfern sender mailbox.

This command is intended for controlled internal smoke tests, never customer lists.
"""
import os
from email.utils import parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Send one test email to the configured Brassfern sender address."

    def handle(self, *args, **options):
        if settings.EMAIL_BACKEND != "core.email_backend.SendlibertyEmailBackend":
            raise CommandError("Sendliberty is not the active email backend.")
        if not os.environ.get("SL_API_KEY") or not os.environ.get("SL_FROM"):
            raise CommandError("SL_API_KEY and SL_FROM must both be configured.")

        recipient = parseaddr(os.environ["SL_FROM"])[1]
        if not recipient:
            raise CommandError("SL_FROM must contain a valid sender email address.")

        message = EmailMultiAlternatives(
            subject="Brassfern email delivery test",
            body=(
                "This is a one-time delivery check for Brassfern.\n\n"
                "Your connected sender account accepted this test message.\n"
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[recipient],
        )
        message.attach_alternative(
            "<p>This is a one-time delivery check for <strong>Brassfern</strong>.</p>"
            "<p>Your connected sender account accepted this test message.</p>",
            "text/html",
        )
        if message.send(fail_silently=False) != 1:
            raise CommandError("Sendliberty did not confirm the test email.")

        self.stdout.write(self.style.SUCCESS(
            "Sendliberty accepted one Brassfern test email for the sender mailbox."
        ))

