"""Send one controlled delivery smoke-test message for Brassfern.

This command sends exactly one message. By default it targets the configured
sender mailbox; an explicit --to override is intended for a single internal test.
"""
import os
from email.utils import parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Send one Brassfern email delivery test."

    def add_arguments(self, parser):
        parser.add_argument(
            "--to",
            dest="recipient",
            help="Explicit single test recipient; defaults to SL_FROM.",
        )

    def handle(self, *args, **options):
        if settings.EMAIL_BACKEND != "core.email_backend.SendlibertyEmailBackend":
            raise CommandError("Sendliberty is not the active email backend.")
        if not os.environ.get("SL_API_KEY") or not os.environ.get("SL_FROM"):
            raise CommandError("SL_API_KEY and SL_FROM must both be configured.")

        configured_sender = parseaddr(os.environ["SL_FROM"])[1]
        if not configured_sender or "@" not in configured_sender:
            raise CommandError("SL_FROM must contain a valid sender email address.")

        recipient_input = options.get("recipient") or os.environ.get("BRASSFERN_TEST_RECIPIENT")
        recipient = parseaddr(recipient_input)[1] if recipient_input else configured_sender
        if (
            not recipient
            or recipient != (recipient_input or configured_sender).strip()
            or recipient.count("@") != 1
            or any(char in recipient for char in ",;\\r\\n")
        ):
            raise CommandError("Provide exactly one valid email address for the test recipient.")

        message = EmailMultiAlternatives(
            subject="Brassfern email delivery test",
            body=(
                "This is a one-time delivery check for Brassfern.\\n\\n"
                "Your connected sender account accepted this test message.\\n"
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
            f"Sendliberty accepted one Brassfern test email for {recipient}."
        ))
