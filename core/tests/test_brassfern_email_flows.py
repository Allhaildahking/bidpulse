import os
from types import SimpleNamespace
from unittest.mock import patch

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


from django.test import TestCase, override_settings
from django.core import mail
from django.urls import reverse

from core.models import User


class VerificationLinkRoundTripTests(TestCase):
    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        DEFAULT_FROM_EMAIL="Brassfern <sender@example.com>",
    )
    @patch.dict(os.environ, {"BRASSFERN_BASE_URL": "https://brassfern.example"}, clear=True)
    def test_sent_verification_link_can_verify_the_account(self):
        user = User.objects.create_user(
            username="roundtrip", email="roundtrip@example.com",
            password="Strong-password-921!",
        )

        self.assertTrue(send_verification_email(user))
        self.assertEqual(len(mail.outbox), 1)
        verification_url = mail.outbox[0].body.splitlines()[0].split(": ", 1)[1]
        token = verification_url.rstrip("/").rsplit("/", 1)[-1]

        confirmation = self.client.get(
            reverse("verify_email", kwargs={"token": token})
        )
        self.assertEqual(confirmation.status_code, 200)
        self.assertContains(confirmation, "Confirm")

        verified = self.client.post(
            reverse("verify_email", kwargs={"token": token})
        )
        self.assertEqual(verified.status_code, 200)
        user.refresh_from_db()
        self.assertIsNotNone(user.email_verified_at)
