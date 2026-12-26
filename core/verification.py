"""Safe customer email verification.

GET only displays a confirmation page. The state change requires a CSRF-protected
POST so automated email link scanners cannot verify an address accidentally.
"""
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from core.models import User


@require_http_methods(["GET", "POST"])
def verify_email(request, token):
    try:
        payload = signing.loads(
            token, salt="bidpulse.email.verify", max_age=24 * 60 * 60
        )
    except (BadSignature, SignatureExpired):
        return render(request, "core/verify_email.html", {"valid": False})

    user = User.objects.filter(pk=payload.get("uid")).first()
    if (
        not user
        or not user.email
        or user.email.casefold() != str(payload.get("email", "")).casefold()
    ):
        return render(request, "core/verify_email.html", {"valid": False})

    if request.method == "POST" and not user.email_verified_at:
        user.email_verified_at = timezone.now()
        user.save(update_fields=["email_verified_at"])

    return render(
        request,
        "core/verify_email.html",
        {"valid": True, "verified": bool(user.email_verified_at)},
    )
