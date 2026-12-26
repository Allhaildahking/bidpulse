import os
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import SimpleTestCase, override_settings


class BrassfernEmailSmokeCommandTests(SimpleTestCase):
    @override_settings(
        EMAIL_BACKEND="core.email_backend.SendlibertyEmailBackend",
        DEFAULT_FROM_EMAIL="Brassfern <sender@example.com>",
    )
    @patch.dict(
        os.environ,
        {"SL_API_KEY": "test-key", "SL_FROM": "Brassfern <sender@example.com>"},
        clear=True,
    )
    @patch(
        "core.management.commands.send_brassfern_test_email.EmailMultiAlternatives"
    )
    def test_sends_one_test_message_to_sender_mailbox(self, email_message):
        email_message.return_value.send.return_value = 1
        output = StringIO()

        call_command("send_brassfern_test_email", stdout=output)

        email_message.assert_called_once()
        self.assertEqual(email_message.call_args.kwargs["to"], ["sender@example.com"])
        email_message.return_value.attach_alternative.assert_called_once()
        email_message.return_value.send.assert_called_once_with(fail_silently=False)
        self.assertIn("accepted one Brassfern test email", output.getvalue())

    @override_settings(EMAIL_BACKEND="core.email_backend.SendlibertyEmailBackend")
    @patch.dict(os.environ, {}, clear=True)
    def test_refuses_to_run_without_sender_credentials(self):
        with self.assertRaisesMessage(CommandError, "SL_API_KEY and SL_FROM must both be configured"):
            call_command("send_brassfern_test_email")

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend")
    @patch.dict(os.environ, {"SL_API_KEY": "test-key", "SL_FROM": "sender@example.com"}, clear=True)
    def test_refuses_to_run_when_sendliberty_is_not_active(self):
        with self.assertRaisesMessage(CommandError, "Sendliberty is not the active email backend"):
            call_command("send_brassfern_test_email")

