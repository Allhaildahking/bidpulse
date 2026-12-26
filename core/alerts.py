"""Idempotent alert scheduling and delivery through the configured email provider."""
import html
import json
import os
from datetime import time, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core.models import Alert, AlertItem, ClientProfile, Match, Subscription

RESEND_URL = "https://api.resend.com/emails"
MAX_ATTEMPTS = 5


class AlertDeliveryError(Exception):
    pass


def _active_plan(user):
    subscription = user.subscriptions.filter(
        status__in=[Subscription.Status.TRIALING, Subscription.Status.ACTIVE]
    ).order_by("-created_at").first()
    if not subscription:
        return Subscription.Plan.STARTER
    return subscription.plan


def _recipient(profile):
    user = profile.user
    destination = (user.notification_email or user.email or "").strip()
    # The account email is the only verified destination until secondary-address verification exists.
    if destination.casefold() != (user.email or "").strip().casefold():
        return ""
    return destination


def _matches_since_last_successful_alert(profile, kind, now):
    """Return active matches not covered by the last successfully sent alert."""
    last_sent_at = Alert.objects.filter(
        profile=profile,
        kind=kind,
        status=Alert.Status.SENT,
        sent_at__isnull=False,
    ).order_by("-sent_at").values_list("sent_at", flat=True).first()
    window_start = last_sent_at or (now - timedelta(days=1))
    return Match.objects.filter(
        profile=profile,
        status=Match.Status.ACTIVE,
        matched_at__gt=window_start,
        matched_at__lte=now,
    ).select_related("notice").order_by("matched_at", "id")


def queue_profile_alerts(now=None):
    """Queue Pro/Agency urgent alerts and Starter daily digests without duplicate keys."""
    now = now or timezone.now()
    counts = {"profiles_checked": 0, "alerts_created": 0, "items_added": 0}
    profiles = ClientProfile.objects.filter(
        is_active=True, archived_at__isnull=True,
        user__email_notifications_enabled=True, user__email_verified_at__isnull=False
    ).select_related("user").prefetch_related("filters")

    for profile in profiles.iterator(chunk_size=100):
        recipient = _recipient(profile)
        if not recipient:
            continue
        counts["profiles_checked"] += 1
        tz = ZoneInfo(profile.user.timezone or "America/New_York")
        local_date = timezone.localtime(now, tz).date()
        plan = _active_plan(profile.user)

        if plan in {Subscription.Plan.PRO, Subscription.Plan.AGENCY}:
            # Recover every active match since the last successful urgent delivery.
            # Include the activation timestamp so a re-opened match can alert again.
            matches = _matches_since_last_successful_alert(profile, Alert.Kind.URGENT, now)
            for match in matches:
                key = f"urgent:{profile.id}:{match.id}:{match.matched_at.isoformat()}"
                alert, created = Alert.objects.get_or_create(
                    idempotency_key=key,
                    defaults={
                        "profile": profile,
                        "kind": Alert.Kind.URGENT,
                        "recipient_email": recipient,
                        "scheduled_for": now,
                    },
                )
                counts["alerts_created"] += int(created)
                if alert.status in {Alert.Status.PENDING, Alert.Status.FAILED}:
                    _, item_created = AlertItem.objects.get_or_create(alert=alert, match=match)
                    counts["items_added"] += int(item_created)
        else:
            # Starter digest is released at 08:00 in the user's own timezone.
            if timezone.localtime(now, tz).time() < time(8, 0):
                continue
            matches = _matches_since_last_successful_alert(profile, Alert.Kind.DIGEST, now)
            if not matches.exists():
                continue

            # Keep retrying one unsent digest instead of creating overlapping daily digests.
            alert = Alert.objects.filter(
                profile=profile,
                kind=Alert.Kind.DIGEST,
                status__in=[Alert.Status.PENDING, Alert.Status.FAILED],
                attempt_count__lt=MAX_ATTEMPTS,
            ).order_by("created_at", "pk").first()
            created = False
            if alert is None:
                key = f"digest:{profile.id}:{local_date.isoformat()}"
                alert, created = Alert.objects.get_or_create(
                    idempotency_key=key,
                    defaults={
                        "profile": profile,
                        "kind": Alert.Kind.DIGEST,
                        "recipient_email": recipient,
                        "scheduled_for": now,
                    },
                )
            counts["alerts_created"] += int(created)
            if alert.status in {Alert.Status.PENDING, Alert.Status.FAILED}:
                for match in matches:
                    _, item_created = AlertItem.objects.get_or_create(alert=alert, match=match)
                    counts["items_added"] += int(item_created)
    return counts


def _unsubscribe_url(user):
    base_url = (os.environ.get("BRASSFERN_BASE_URL") or os.environ.get("BIDPULSE_BASE_URL", "")).rstrip("/")
    if not base_url:
        return ""
    token = signing.dumps({"uid": user.pk}, salt="bidpulse.email.unsubscribe")
    return base_url + reverse("unsubscribe", kwargs={"token": token})


def _unsubscribe_headers(user):
    """Build RFC 8058 headers for mailbox-provider one-click unsubscribe."""
    base_url = (os.environ.get("BRASSFERN_BASE_URL") or os.environ.get("BIDPULSE_BASE_URL", "")).rstrip("/")
    if not base_url.startswith("https://"):
        return {}
    token = signing.dumps({"uid": user.pk}, salt="bidpulse.email.unsubscribe")
    url = base_url + reverse("unsubscribe_one_click", kwargs={"token": token})
    return {
        "List-Unsubscribe": f"<{url}>",
        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
    }


def _email_content(alert):
    items = list(
        alert.items.filter(match__status=Match.Status.ACTIVE)
        .select_related("match__notice")
        .order_by("match__matched_at")
    )
    if not items:
        raise AlertDeliveryError("Alert has no items.")
    urgent = alert.kind == Alert.Kind.URGENT
    subject = ("New procurement match: " if urgent else "Your Brassfern daily opportunities: ") + alert.profile.name
    rows = []
    text_rows = []
    for item in items:
        notice = item.match.notice
        title = notice.title or "Untitled opportunity"
        link = notice.ui_link or "https://sam.gov/search/"
        # Treat source URLs as untrusted even though ingestion also validates them.
        if not link.startswith("https://") or not (
            link.split("/", 3)[2].lower() == "sam.gov"
            or link.split("/", 3)[2].lower().endswith(".sam.gov")
        ):
            link = "https://sam.gov/search/"
        deadline = timezone.localtime(notice.response_deadline, ZoneInfo(alert.profile.user.timezone or "America/New_York")).strftime("%Y-%m-%d %H:%M %Z") if notice.response_deadline else "Not provided"
        agency = notice.agency_name or "Agency not listed"
        rows.append(
            "<li><a href=\"" + html.escape(link, quote=True) + "\">" + html.escape(title) +
            "</a><br>" + html.escape(agency) + " · " + html.escape(notice.solicitation_number or "No solicitation number") +
            "<br>Response deadline: " + html.escape(deadline) + "</li>"
        )
        text_rows.append(f"- {title}\n  {agency} | {notice.solicitation_number or 'No solicitation number'}\n  Deadline: {deadline}\n  {link}")
    heading = "A new opportunity matched your profile." if urgent else "Here are today's matched opportunities."
    unsubscribe_url = _unsubscribe_url(alert.profile.user)
    unsubscribe_html = (
        '<p style="color:#667085;font-size:12px"><a href="' +
        html.escape(unsubscribe_url, quote=True) + '">Unsubscribe from Brassfern alerts</a></p>'
        if unsubscribe_url else ""
    )
    html_body = (
        "<div style=\"font-family:Arial,sans-serif;max-width:640px;margin:auto\">"
        "<h2>Brassfern</h2><p>" + html.escape(heading) + "</p><h3>" +
        html.escape(alert.profile.name) + "</h3><ul>" + "".join(rows) +
        "</ul><p>Review opportunities and deadlines on SAM.gov before submitting.</p>" +
        unsubscribe_html + "</div>"
    )
    text_body = f"Brassfern\n{heading}\nProfile: {alert.profile.name}\n\n" + "\n\n".join(text_rows)
    if unsubscribe_url:
        text_body += f"\n\nUnsubscribe: {unsubscribe_url}"
    return subject, html_body, text_body


def send_resend_email(alert, *, api_key=None, from_email=None, opener=urlopen):
    api_key = api_key or os.environ.get("RESEND_API_KEY")
    from_email = from_email or os.environ.get("RESEND_FROM_EMAIL")
    if not api_key or not from_email:
        raise AlertDeliveryError("RESEND_API_KEY and RESEND_FROM_EMAIL must be configured.")
    subject, html_body, text_body = _email_content(alert)
    payload = {
        "from": from_email,
        "to": [alert.recipient_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    unsubscribe_headers = _unsubscribe_headers(alert.profile.user)
    if unsubscribe_headers:
        payload["headers"] = unsubscribe_headers
    request = Request(
        RESEND_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": alert.idempotency_key,
        },
        method="POST",
    )
    try:
        with opener(request, timeout=20) as response:
            status = response.status
            body = json.loads(response.read() or b"{}")
    except HTTPError as exc:
        raise AlertDeliveryError(f"Resend returned HTTP {exc.code}.") from exc
    except (URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
        raise AlertDeliveryError(f"Resend request failed ({type(exc).__name__}).") from exc
    if status not in {200, 201} or not body.get("id"):
        raise AlertDeliveryError("Resend did not confirm email acceptance.")
    return body["id"]



def send_sendliberty_email(alert):
    """Deliver one alert through the configured Django Sendliberty backend."""
    if settings.EMAIL_BACKEND != "core.email_backend.SendlibertyEmailBackend":
        raise AlertDeliveryError("Sendliberty is not the active email backend.")
    if not os.environ.get("SL_API_KEY") or not os.environ.get("SL_FROM"):
        raise AlertDeliveryError("SL_API_KEY and SL_FROM must be configured.")
    if not settings.DEFAULT_FROM_EMAIL:
        raise AlertDeliveryError("The Brassfern sender address is not configured.")

    subject, html_body, text_body = _email_content(alert)
    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[alert.recipient_email],
    )
    message.attach_alternative(html_body, "text/html")
    if message.send(fail_silently=False) != 1:
        raise AlertDeliveryError("The configured email provider did not confirm alert acceptance.")
    return True


def deliver_pending_alerts(*, limit=50, sender=None, now=None):
    """Claim alerts transactionally, send outside the lock, and persist outcomes."""
    now = now or timezone.now()
    if limit < 1:
        raise ValueError("limit must be at least 1.")
    counts = {"sent": 0, "failed": 0, "skipped": 0}
    if sender is None:
        if settings.EMAIL_BACKEND == "core.email_backend.SendlibertyEmailBackend":
            sender = send_sendliberty_email
            provider_ready = bool(os.environ.get("SL_API_KEY") and os.environ.get("SL_FROM"))
        elif settings.EMAIL_BACKEND == "core.email_backend.ResendEmailBackend":
            sender = send_resend_email
            provider_ready = bool(os.environ.get("RESEND_API_KEY") and os.environ.get("RESEND_FROM_EMAIL"))
        else:
            sender = None
            provider_ready = False
        if not provider_ready:
            counts["skipped"] = Alert.objects.filter(
                status__in=[Alert.Status.PENDING, Alert.Status.FAILED], attempt_count__lt=MAX_ATTEMPTS
            ).count()
            return counts
    elif sender is send_resend_email and (
        not os.environ.get("RESEND_API_KEY") or not os.environ.get("RESEND_FROM_EMAIL")
    ):
        counts["skipped"] = Alert.objects.filter(
            status__in=[Alert.Status.PENDING, Alert.Status.FAILED], attempt_count__lt=MAX_ATTEMPTS
        ).count()
        return counts
    elif sender is send_sendliberty_email and (
        not os.environ.get("SL_API_KEY") or not os.environ.get("SL_FROM")
    ):
        counts["skipped"] = Alert.objects.filter(
            status__in=[Alert.Status.PENDING, Alert.Status.FAILED], attempt_count__lt=MAX_ATTEMPTS
        ).count()
        return counts
    stale_before = now - timedelta(minutes=20)
    Alert.objects.filter(status=Alert.Status.SENDING, updated_at__lt=stale_before).update(status=Alert.Status.PENDING)

    alert_ids = list(
        Alert.objects.filter(
            status__in=[Alert.Status.PENDING, Alert.Status.FAILED],
            attempt_count__lt=MAX_ATTEMPTS,
        ).filter(
            Q(scheduled_for__isnull=True) | Q(scheduled_for__lte=now)
        ).order_by("scheduled_for", "created_at").values_list("id", flat=True)[:limit]
    )
    for alert_id in alert_ids:
        with transaction.atomic():
            alert = Alert.objects.select_for_update().select_related("profile__user").get(pk=alert_id)
            if alert.status not in {Alert.Status.PENDING, Alert.Status.FAILED} or alert.attempt_count >= MAX_ATTEMPTS:
                counts["skipped"] += 1
                continue

            profile = alert.profile
            user = profile.user
            current_recipient = _recipient(profile)
            if (
                not profile.is_active
                or profile.archived_at is not None
                or not user.email_notifications_enabled
                or not user.email_verified_at
                or not current_recipient
                or current_recipient.casefold() != alert.recipient_email.casefold()
            ):
                alert.status = Alert.Status.CANCELLED
                alert.last_error = "Delivery cancelled because the profile or verified email is no longer eligible."
                alert.save(update_fields=["status", "last_error", "updated_at"])
                counts["skipped"] += 1
                continue

            if not alert.items.filter(match__status=Match.Status.ACTIVE).exists():
                alert.status = Alert.Status.CANCELLED
                alert.last_error = "Delivery cancelled because no active matches remain."
                alert.save(update_fields=["status", "last_error", "updated_at"])
                counts["skipped"] += 1
                continue

            alert.status = Alert.Status.SENDING
            alert.attempt_count += 1
            alert.last_error = ""
            alert.save(update_fields=["status", "attempt_count", "last_error", "updated_at"])
        try:
            sender(alert)
        except Exception as exc:
            alert.status = Alert.Status.FAILED
            # Never persist arbitrary transport/client exception text; it can contain secrets.
            alert.last_error = (
                str(exc)[:1000] if isinstance(exc, AlertDeliveryError)
                else f"Delivery failed ({type(exc).__name__})."
            )
            alert.save(update_fields=["status", "last_error", "updated_at"])
            counts["failed"] += 1
        else:
            alert.status = Alert.Status.SENT
            alert.sent_at = timezone.now()
            alert.last_error = ""
            alert.save(update_fields=["status", "sent_at", "last_error", "updated_at"])
            counts["sent"] += 1
    return counts


def process_alerts(now=None, limit=50):
    queued = queue_profile_alerts(now=now)
    delivered = deliver_pending_alerts(now=now, limit=limit)
    return {"queued": queued, "delivery": delivered}
