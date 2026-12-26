import json
import os
from datetime import datetime, timedelta, timezone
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


    @patch.dict(os.environ, {"SL_API_KEY": "test-key", "SL_FROM": "sender@gmail.com"})
    @patch("core.email_backend.time.sleep")
    @patch("core.email_backend.urlopen")
    def test_retries_after_numeric_retry_after(self, urlopen, sleep):
        from urllib.error import HTTPError

        urlopen.side_effect = [
            HTTPError(
                "https://sendliberty.com/api/send",
                429,
                "Rate limited",
                {"Retry-After": "2"},
                None,
            ),
            FakeResponse({"success": True, "messageId": "msg_retry"}),
        ]
        message = EmailMultiAlternatives("Subject", "Body", to=["customer@example.com"])

        sent = SendlibertyEmailBackend().send_messages([message])

        self.assertEqual(sent, 1)
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(2.0)

    @patch.dict(os.environ, {"SL_API_KEY": "test-key", "SL_FROM": "sender@gmail.com"})
    @patch("core.email_backend.time.sleep")
    @patch("core.email_backend.urlopen")
    def test_parses_http_date_retry_after(self, urlopen, sleep):
        from urllib.error import HTTPError

        retry_at = datetime.now(timezone.utc) + timedelta(seconds=2)
        retry_header = retry_at.strftime("%a, %d %b %Y %H:%M:%S GMT")
        urlopen.side_effect = [
            HTTPError(
                "https://sendliberty.com/api/send",
                429,
                "Rate limited",
                {"Retry-After": retry_header},
                None,
            ),
            FakeResponse({"success": True, "messageId": "msg_retry_date"}),
        ]
        message = EmailMultiAlternatives("Subject", "Body", to=["customer@example.com"])

        sent = SendlibertyEmailBackend().send_messages([message])

        self.assertEqual(sent, 1)
        self.assertEqual(urlopen.call_count, 2)
        self.assertGreaterEqual(sleep.call_args.args[0], 0)
        self.assertLessEqual(sleep.call_args.args[0], 2)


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
