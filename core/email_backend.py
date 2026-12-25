"""Minimal Django email backend using the Resend API."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.core.mail.backends.base import BaseEmailBackend


class ResendEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        api_key = os.environ.get("RESEND_API_KEY")
        from_email = os.environ.get("RESEND_FROM_EMAIL")
        if not api_key or not from_email:
            if self.fail_silently:
                return 0
            raise RuntimeError("Resend email delivery is not configured.")

        sent = 0
        for message in email_messages:
            payload = {
                "from": message.from_email or from_email,
                "to": list(message.to),
                "subject": message.subject,
                "text": message.body,
            }
            for alternative, mimetype in getattr(message, "alternatives", []):
                if mimetype == "text/html":
                    payload["html"] = alternative
            request = Request(
                "https://api.resend.com/emails",
                data=json.dumps(payload).encode(),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urlopen(request, timeout=20) as response:
                    result = json.loads(response.read() or b"{}")
                    if response.status not in {200, 201} or not result.get("id"):
                        raise RuntimeError("Resend did not confirm email acceptance.")
            except (HTTPError, URLError, TimeoutError, ValueError, RuntimeError):
                if self.fail_silently:
                    continue
                raise
            sent += 1
        return sent



class SendlibertyEmailBackend(BaseEmailBackend):
    """Send transactional email through a connected Gmail account via Sendliberty."""

    endpoint = "https://sendliberty.com/api/send"

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        api_key = os.environ.get("SL_API_KEY")
        default_from = os.environ.get("SL_FROM")
        if not api_key or not default_from:
            if self.fail_silently:
                return 0
            raise RuntimeError("Sendliberty email delivery is not configured.")

        from django.utils.html import escape

        sent = 0
        for message in email_messages:
            sender = message.from_email or default_from
            alternatives = getattr(message, "alternatives", [])
            html_body = next(
                (body for body, mimetype in alternatives if mimetype == "text/html"),
                f"<pre>{escape(message.body)}</pre>",
            )
            payload = {
                "from": sender,
                "to": list(message.to),
                "subject": message.subject,
                "html": html_body,
                "text": message.body,
            }
            if getattr(message, "cc", None):
                payload["cc"] = list(message.cc)
            if getattr(message, "bcc", None):
                payload["bcc"] = list(message.bcc)
            if getattr(message, "reply_to", None):
                payload["replyTo"] = message.reply_to[0]

            request = Request(
                self.endpoint,
                data=json.dumps(payload).encode(),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )

            for attempt in range(2):
                try:
                    with urlopen(request, timeout=20) as response:
                        result = json.loads(response.read() or b"{}")
                        if (
                            response.status not in {200, 201, 202}
                            or not result.get("success")
                            or not result.get("messageId")
                        ):
                            raise RuntimeError(
                                "Sendliberty did not confirm email acceptance."
                            )
                except HTTPError as exc:
                    if exc.code == 429 and attempt == 0:
                        try:
                            delay = float(exc.headers.get("Retry-After", "1"))
                        except (TypeError, ValueError):
                            delay = 1
                        time.sleep(min(max(delay, 0), 5))
                        continue
                    if self.fail_silently:
                        break
                    raise
                except (URLError, TimeoutError, ValueError, RuntimeError):
                    if self.fail_silently:
                        break
                    raise
                else:
                    sent += 1
                    break
        return sent
