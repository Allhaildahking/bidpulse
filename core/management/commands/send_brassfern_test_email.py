"""Send one controlled delivery smoke-test message for Brassfern."""

import os
from email.utils import parseaddr

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.core.exceptions import ValidationError


class Command(BaseCommand):
    help = "Send one Brassfern email delivery test."

    def add_arguments(self, parser):
        parser.add_argument(
            "--to",
            dest="recipient",
            help="One explicit test recipient; defaults to the configured sender.",
        )

    def handle(self, *args, **options):
        if settings.EMAIL_BACKEND != "core.email_backend.SendlibertyEmailBackend":
            raise CommandError("Sendliberty is not the active email backend.")

        api_key = os.environ.get("SL_API_KEY")
        configured_from = os.environ.get("SL_FROM")
        if not api_key or not configured_from:
            raise CommandError("SL_API_KEY and SL_FROM must both be configured.")

        sender = parseaddr(configured_from)[1]
        try:
            validate_email(sender)
        except ValidationError as exc:
            raise CommandError("SL_FROM must contain a valid sender email address.") from exc

        recipient_input = options.get("recipient") or os.environ.get(
            "BRASSFERN_TEST_RECIPIENT"
        )
        recipient = (recipient_input or sender).strip()
        parsed_recipient = parseaddr(recipient)[1]
        if parsed_recipient != recipient or any(char in recipient for char in ",;\\r\\n"):
            raise CommandError("Provide exactly one email address as the test recipient.")
        try:
            validate_email(recipient)
        except ValidationError as exc:
            raise CommandError("The test recipient must be a valid email address.") from exc

        message = EmailMultiAlternatives(
            subject="Brassfern email delivery test",
            body=(
                "This is a one-time delivery check for Brassfern.\n\n"
                "Sendliberty accepted this test message for delivery.\n"
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[recipient],
        )
        message.attach_alternative(
            "<p>This is a one-time delivery check for <strong>Brassfern</strong>.</p>"
            "<p>Sendliberty accepted this test message for delivery.</p>",
            "text/html",
        )

        if message.send(fail_silently=False) != 1:
            raise CommandError("Sendliberty did not confirm the test email.")

        self.stdout.write(
            self.style.SUCCESS(
                f"Sendliberty accepted one Brassfern test email for {recipient}."
            )
        )
