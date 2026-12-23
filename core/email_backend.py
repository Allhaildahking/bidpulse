"""Minimal Django email backend using the Resend API."""
import json
import os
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
