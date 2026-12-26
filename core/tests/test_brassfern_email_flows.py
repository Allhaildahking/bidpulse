import os
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import CommandError
from django.test import SimpleTestCase, override_settings

from core.accounts import send_verification_email


class BrassfernVerificationEmailTests(SimpleTestCase):
    @override_settings(
        EMAIL_BACKEND="core.email_backend.SendlibertyEmailBackend",
        DEFAULT_FROM_EMAIL="Brassfern <sender@gmail.com>",
    )
    @patch.dict(
        os.environ,
        {
            "SL_API_KEY": "test-key",
            "SL_FROM": "sender@gmail.com",
            "BIDPULSE_BASE_URL": "https://brassfern.example",
        },
        clear=True,
    )
    @patch("core.accounts.EmailMultiAlternatives")
    def test_verification_uses_configured_email_backend(self, email_message):
        email_message.return_value.send.return_value = 1
        user = SimpleNamespace(pk=123, email="customer@example.com")

        result = send_verification_email(user)

        self.assertTrue(result)
        kwargs = email_message.call_args.kwargs
        self.assertEqual(kwargs["subject"], "Verify your Brassfern email")
        self.assertEqual(kwargs["from_email"], "Brassfern <sender@gmail.com>")
        self.assertEqual(kwargs["to"], ["customer@example.com"])
        self.assertIn("brassfern.example", kwargs["body"])
        html_body = email_message.return_value.attach_alternative.call_args.args[0]
        self.assertIn("Brassfern opportunity alerts", html_body)
        email_message.return_value.send.assert_called_once_with(fail_silently=False)

    @override_settings(
        EMAIL_BACKEND="core.email_backend.SendlibertyEmailBackend",
        DEFAULT_FROM_EMAIL="Brassfern <sender@gmail.com>",
    )
    @patch.dict(os.environ, {}, clear=True)
    def test_verification_refuses_to_send_without_public_base_url(self):
        user = SimpleNamespace(pk=123, email="customer@example.com")

        with self.assertRaisesMessage(RuntimeError, "Email verification is not configured"):
            send_verification_email(user)
