"""Customer email verification using short-lived signed tokens and Resend."""
import json
import os
from urllib.request import Request, urlopen

from django.core import signing
from django.urls import reverse

RESEND_URL = "https://api.resend.com/emails"


def send_verification_email(user, *, opener=urlopen):
    api_key = os.environ.get("RESEND_API_KEY")
    from_email = os.environ.get("RESEND_FROM_EMAIL")
    base_url = os.environ.get("BIDPULSE_BASE_URL", "").rstrip("/")
    if not api_key or not from_email or not base_url:
        raise RuntimeError("Email verification is not configured.")
    token = signing.dumps(
        {"uid": user.pk, "email": user.email.casefold()},
        salt="bidpulse.email.verify",
    )
    url = base_url + reverse("verify_email", kwargs={"token": token})
    payload = {
        "from": from_email,
        "to": [user.email],
        "subject": "Verify your BidPulse email",
        "html": (
            "<div style='font-family:Arial,sans-serif;max-width:600px;margin:auto'>"
            "<h2>Verify your email</h2><p>Confirm this address to receive BidPulse opportunity alerts.</p>"
            f"<p><a href='{url}'>Verify email address</a></p>"
            "<p>This link expires in 24 hours. If you did not create this account, ignore this email.</p></div>"
        ),
        "text": f"Verify your BidPulse email: {url}\nThis link expires in 24 hours.",
    }
    request = Request(
        RESEND_URL,
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": f"verify:{user.pk}:{user.email.casefold()}",
        },
        method="POST",
    )
    with opener(request, timeout=20) as response:
        body = json.loads(response.read() or b"{}")
        if response.status not in {200, 201} or not body.get("id"):
            raise RuntimeError("Resend did not confirm verification email acceptance.")
    return body["id"]
