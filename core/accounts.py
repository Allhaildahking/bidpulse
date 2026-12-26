"""Customer email verification using short-lived signed tokens and Django email backends."""
import html
import os

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse


def send_verification_email(user):
    base_url = (
        os.environ.get("BRASSFERN_BASE_URL")
        or os.environ.get("BIDPULSE_BASE_URL", "")
    ).rstrip("/")
    if not base_url or not settings.DEFAULT_FROM_EMAIL:
        raise RuntimeError("Email verification is not configured.")

    token = signing.dumps(
        {"uid": user.pk, "email": user.email.casefold()},
        # Preserve the legacy salt so already-issued verification links remain valid.\n        salt="bidpulse.email.verify",
    )
    url = base_url + reverse("verify_email", kwargs={"token": token})
    safe_url = html.escape(url, quote=True)
    message = EmailMultiAlternatives(
        subject="Verify your Brassfern email",
        body=(
            f"Verify your Brassfern email: {url}\n"
            "This link expires in 24 hours. If you did not create this account, ignore this email."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
    )
    message.attach_alternative(
        '<div style="font-family:Arial,sans-serif;max-width:600px;margin:auto">'
        "<h2>Verify your email</h2>"
        "<p>Confirm this address to receive Brassfern opportunity alerts.</p>"
        f'<p><a href="{safe_url}">Verify email address</a></p>'
        "<p>This link expires in 24 hours. If you did not create this account, ignore this email.</p></div>",
        "text/html",
    )
    if message.send(fail_silently=False) != 1:
        raise RuntimeError("The configured email provider did not confirm verification email acceptance.")
    return True
