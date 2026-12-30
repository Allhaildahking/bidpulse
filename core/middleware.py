"""Database-backed throttling and response hardening for Brassfern."""
import hashlib
import hmac
import math
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.http import HttpResponse
from django.utils import timezone

from core.models import RateLimitBucket


def _client_ip(request):
    remote_addr = request.META.get("REMOTE_ADDR", "")
    if getattr(settings, "BRASSFERN_TRUST_X_FORWARDED_FOR", False):
        # Render sits behind Cloudflare, so the last forwarded entry can be a
        # proxy shared by every visitor. Cloudflare sets this header itself,
        # replacing anything a client sends.
        visitor = request.META.get("HTTP_CF_CONNECTING_IP", "").strip()
        if visitor:
            return visitor[:64]
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            # On the configured reverse-proxy deployment, the proxy appends the
            # client address. Use the rightmost value, not attacker-controlled
            # leftmost entries in a forwarded chain.
            return forwarded.split(",")[-1].strip()[:64] or remote_addr
    return remote_addr[:64] or "unknown"


def _digest(scope, value):
    secret = str(settings.SECRET_KEY).encode("utf-8")
    message = f"brassfern-rate-limit:{scope}:{value}".encode("utf-8")
    return hmac.new(secret, message, hashlib.sha256).hexdigest()


def _bucket_keys(request, endpoint):
    ip = _client_ip(request)
    path = request.path_info
    keys = [("ip", ip)]

    if endpoint in {"login", "admin_login"}:
        identity = request.POST.get("username", "").strip().casefold()
        if identity:
            keys.append(("identity", identity))
    elif endpoint == "password_reset":
        identity = request.POST.get("email", "").strip().casefold()
        if identity:
            keys.append(("identity", identity))
    elif endpoint == "password_reset_confirm":
        keys.append(("token", path))
    elif endpoint == "verify_email":
        # Do not store the signed verification token or email address.
        keys.append(("token", path))
    elif endpoint in {"resend_verification", "account_delete", "profile_create", "profile_filter", "feedback"}:
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            keys.append(("account", str(user.pk)))

    return [_digest(f"{endpoint}:{scope}", value) for scope, value in keys]


def _locked_bucket(key_hash, now):
    RateLimitBucket.objects.get_or_create(
        key_hash=key_hash,
        defaults={"window_started_at": now, "attempts": 0},
    )
    return RateLimitBucket.objects.select_for_update().get(key_hash=key_hash)


def _check_bucket(bucket, now, window, maximum):
    """Return retry seconds, resetting an expired fixed window in place."""
    window_end = bucket.window_started_at + window
    if now >= window_end:
        bucket.window_started_at = now
        bucket.attempts = 0
        bucket.blocked_until = None
        window_end = now + window

    if bucket.blocked_until and bucket.blocked_until > now:
        return math.ceil((bucket.blocked_until - now).total_seconds())
    if bucket.attempts >= maximum:
        bucket.blocked_until = window_end
        return max(1, math.ceil((window_end - now).total_seconds()))
    return 0


def _save_bucket(bucket):
    bucket.save(
        update_fields=[
            "window_started_at", "attempts", "blocked_until", "updated_at"
        ]
    )


def _consume_buckets(key_hashes, policy):
    now = timezone.now()
    window = timedelta(seconds=int(policy["window_seconds"]))
    maximum = int(policy["max_attempts"])
    ordered_keys = list(key_hashes)
    if not ordered_keys:
        return 0

    # Always check the IP bucket before creating identity/token buckets. Once
    # an IP is blocked, random tokens cannot create unbounded rows in PostgreSQL.
    with transaction.atomic():
        ip_bucket = _locked_bucket(ordered_keys[0], now)
        retry_after = _check_bucket(ip_bucket, now, window, maximum)
        if retry_after:
            _save_bucket(ip_bucket)
            return retry_after

        secondary_buckets = [
            _locked_bucket(key_hash, now)
            for key_hash in sorted(set(ordered_keys[1:]))
        ]
        secondary_retry = 0
        for bucket in secondary_buckets:
            secondary_retry = max(
                secondary_retry, _check_bucket(bucket, now, window, maximum)
            )

        # Count the request against the IP even when its account/token bucket
        # is already blocked, but do not create any further secondary buckets.
        ip_bucket.attempts += 1
        _save_bucket(ip_bucket)

        if secondary_retry:
            for bucket in secondary_buckets:
                _save_bucket(bucket)
            return secondary_retry

        for bucket in secondary_buckets:
            bucket.attempts += 1
            _save_bucket(bucket)

    return 0


class PersistentAuthRateLimitMiddleware:
    """Rate-limit authentication, recovery and costly account mutations."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        endpoint = self._endpoint(request)
        if endpoint:
            policies = getattr(settings, "BRASSFERN_RATE_LIMITS", {})
            policy = policies.get(endpoint)
            if policy:
                retry_after = _consume_buckets(_bucket_keys(request, endpoint), policy)
                if retry_after:
                    response = HttpResponse(
                        "Too many attempts. Please wait before trying again.",
                        status=429,
                        content_type="text/plain; charset=utf-8",
                    )
                    response["Retry-After"] = str(retry_after)
                    response["Cache-Control"] = "no-store"
                    return response
        return self.get_response(request)

    @staticmethod
    def _endpoint(request):
        if request.method != "POST":
            return None
        path = request.path_info
        if path == "/accounts/login/":
            return "login"
        if path == "/admin/login/":
            return "admin_login"
        if path == "/accounts/signup/":
            return "signup"
        if path == "/accounts/password-reset/":
            return "password_reset"
        if path.startswith("/accounts/reset/") and not path.endswith("/complete/"):
            return "password_reset_confirm"
        if path.startswith("/verify-email/"):
            return "verify_email"
        if path == "/settings/resend-verification/":
            return "resend_verification"
        if path == "/settings/delete-account/":
            return "account_delete"
        if path == "/help/":
            return "feedback"
        if path == "/profiles/new/":
            return "profile_create"
        if re.fullmatch(r"/profiles/\d+/", path) and request.POST.get("action") == "add_filter":
            return "profile_filter"
        return None


class SecurityHeadersMiddleware:
    """Apply a restrictive CSP and browser security headers outside local debug."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not settings.DEBUG:
            script_policy = "'self' 'unsafe-inline'" if request.path_info.startswith("/admin/") else "'self'"
            response["Content-Security-Policy"] = (
                "default-src 'self'; base-uri 'self'; object-src 'none'; "
                "frame-ancestors 'none'; form-action 'self'; "
                f"script-src {script_policy}; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                "font-src 'self' data:; connect-src 'self'; upgrade-insecure-requests"
            )
            response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
            response["X-Permitted-Cross-Domain-Policies"] = "none"
        return response
