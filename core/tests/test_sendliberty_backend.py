import json
import os
from unittest.mock import patch

from django.core.mail import EmailMultiAlternatives
from django.test import SimpleTestCase

from core.email_backend import SendlibertyEmailBackend


class FakeResponse:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode()


class SendlibertyEmailBackendTests(SimpleTestCase):
    @patch.dict(os.environ, {"SL_API_KEY": "test-key", "SL_FROM": "sender@gmail.com"})
    @patch("core.email_backend.urlopen")
    def test_sends_html_and_text_using_connected_sender(self, urlopen):
        urlopen.return_value = FakeResponse({"success": True, "messageId": "msg_123"})
        message = EmailMultiAlternatives(
            "Verify your email",
            "Open this link to verify.",
            from_email="sender@gmail.com",
            to=["customer@example.com"],
        )
        message.attach_alternative("<p>Verify your email</p>", "text/html")

        sent = SendlibertyEmailBackend().send_messages([message])

        self.assertEqual(sent, 1)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://sendliberty.com/api/send")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")
        payload = json.loads(request.data)
        self.assertEqual(payload["from"], "sender@gmail.com")
        self.assertEqual(payload["to"], ["customer@example.com"])
        self.assertEqual(payload["html"], "<p>Verify your email</p>")
        self.assertEqual(payload["text"], "Open this link to verify.")

    @patch.dict(os.environ, {}, clear=True)
    def test_requires_api_key_and_sender(self):
        with self.assertRaisesMessage(RuntimeError, "Sendliberty email delivery is not configured."):
            SendlibertyEmailBackend().send_messages([
                EmailMultiAlternatives("Subject", "Body", to=["customer@example.com"])
            ])

    @patch.dict(os.environ, {"SL_API_KEY": "test-key", "SL_FROM": "sender@gmail.com"})
    @patch("core.email_backend.urlopen")
    def test_fail_silently_skips_failed_message(self, urlopen):
        from urllib.error import HTTPError

        urlopen.side_effect = HTTPError(
            "https://sendliberty.com/api/send", 429, "Rate limited", {}, None
        )
        message = EmailMultiAlternatives("Subject", "Body", to=["customer@example.com"])

        self.assertEqual(SendlibertyEmailBackend(fail_silently=True).send_messages([message]), 0)
