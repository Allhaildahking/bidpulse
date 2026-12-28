"""Idempotent alert scheduling and delivery through the configured email provider."""
import html
import json
import os
from datetime import datetime, time, timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import F, Q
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


def _has_successful_alert_for_activation(match, kind=None):
    """Check AlertItem history for a successful email covering this activation."""
    items = AlertItem.objects.filter(
        match=match,
        created_at__gte=match.matched_at,
        alert__status=Alert.Status.SENT,
        alert__sent_at__isnull=False,
    )
    if kind:
        items = items.filter(alert__kind=kind)
    return items.exists()


def _has_digest_delivery_for_activation(match):
    """Treat sent or retryable digest items as covered, but not exhausted failures."""
    items = AlertItem.objects.filter(
        match=match,
        created_at__gte=match.matched_at,
        alert__kind=Alert.Kind.DIGEST,
    ).exclude(alert__status=Alert.Status.CANCELLED)
    for item in items.select_related("alert"):
        alert = item.alert
        if alert.status == Alert.Status.SENT:
            return True
        if alert.status in {Alert.Status.PENDING, Alert.Status.SENDING}:
            return True
        if alert.status == Alert.Status.FAILED and alert.attempt_count < MAX_ATTEMPTS:
            return True
    return False


def _has_urgent_delivery_for_activation(match, now):
    """Avoid digest duplication while an urgent delivery is pending or has succeeded."""
    items = AlertItem.objects.filter(
        match=match,
        created_at__gte=match.matched_at,
        alert__kind=Alert.Kind.URGENT,
    ).exclude(alert__status=Alert.Status.CANCELLED)
    for item in items.select_related("alert"):
        alert = item.alert
        if alert.status == Alert.Status.SENT:
            return True
        if alert.status in {Alert.Status.PENDING, Alert.Status.SENDING}:
            return True
        if alert.status == Alert.Status.FAILED and alert.attempt_count < MAX_ATTEMPTS:
            return True
    return False


def _match_is_current(match, now):
    notice = match.notice
    return (
        match.status == Match.Status.ACTIVE
        and notice.is_active
        and (notice.response_deadline is None or notice.response_deadline > now)
    )


def _urgent_deadline_eligible(match, now):
    if match.digest_only:
        return False
    notice = match.notice
    expires = notice.response_deadline
    # Without a stated timezone, warn against the earliest possible deadline.
    warn_from = notice.urgent_deadline or expires
    return expires is not None and now < expires and warn_from <= now + timedelta(hours=48)


def _profile_matches(profile, now):
    return Match.objects.filter(
        profile=profile,
        status=Match.Status.ACTIVE,
        alerts_suppressed=False,
        notice__is_active=True,
    ).filter(
        Q(notice__response_deadline__isnull=True)
        | Q(notice__response_deadline__gt=now)
    ).select_related("notice").order_by(
        F("notice__response_deadline").asc(nulls_last=True),
        "matched_at",
        "id",
    )


def queue_profile_alerts(now=None):
    """Queue one local-day digest for every plan and separate Pro/Agency urgent alerts."""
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
        local_now = timezone.localtime(now, tz)
        local_date = local_now.date()
        plan = _active_plan(profile.user)
        matches = list(_profile_matches(profile, now))

        # Cancel stale urgent items even if the account has since downgraded.
        queued_urgent = Alert.objects.filter(
            profile=profile,
            kind=Alert.Kind.URGENT,
            status__in=[Alert.Status.PENDING, Alert.Status.FAILED],
            attempt_count__lt=MAX_ATTEMPTS,
        ).prefetch_related("items__match__notice")
        for urgent_alert in queued_urgent:
            urgent_items = list(urgent_alert.items.all())
            if (
                len(urgent_items) != 1
                or not _match_is_current(urgent_items[0].match, now)
                or urgent_items[0].created_at < urgent_items[0].match.matched_at
                or not _urgent_deadline_eligible(urgent_items[0].match, now)
            ):
                urgent_alert.status = Alert.Status.CANCELLED
                urgent_alert.last_error = "Urgent alert cancelled because its match is inactive or its deadline is outside the 48-hour window."
                urgent_alert.save(update_fields=["status", "last_error", "updated_at"])

        if plan in {Subscription.Plan.PRO, Subscription.Plan.AGENCY}:
            # One urgent alert per activation, and only for an actual future deadline
            # no more than 48 hours away. The activation timestamp makes reactivation
            # eligible without repeating a successful alert for the previous activation.
            for match in matches:
                if not _urgent_deadline_eligible(match, now):
                    continue
                if _has_successful_alert_for_activation(match, Alert.Kind.URGENT):
                    continue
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
                # A cancelled, never-attempted alert may become eligible again if
                # the deadline moves back inside the window or the plan is restored.
                if alert.status == Alert.Status.CANCELLED and alert.attempt_count == 0:
                    alert.status = Alert.Status.PENDING
                    alert.recipient_email = recipient
                    alert.scheduled_for = now
                    alert.last_error = ""
                    alert.save(update_fields=[
                        "status", "recipient_email", "scheduled_for", "last_error", "updated_at"
                    ])
                counts["alerts_created"] += int(created)
                # Never mutate the contents after the first delivery attempt.
                if alert.status == Alert.Status.PENDING and alert.attempt_count == 0:
                    _, item_created = AlertItem.objects.get_or_create(
                        alert=alert, match=match, defaults={"created_at": now}
                    )
                    counts["items_added"] += int(item_created)


        # All plans receive a daily digest, released no earlier than 08:00 local time.
        if local_now.time() < time(8, 0):
            continue

        digest_key = f"digest:{profile.id}:{local_date.isoformat()}"
        digest_matches = [
            match for match in matches
            if not _has_digest_delivery_for_activation(match)
            and not _has_urgent_delivery_for_activation(match, now)
        ]
        if not digest_matches:
            continue

        # A single digest key enforces at most one digest per profile/local day.
        alert = Alert.objects.filter(idempotency_key=digest_key).first()
        created = False
        if alert is None:
            local_release = timezone.make_aware(
                datetime.combine(local_date, time(8, 0)), tz
            )
            alert, created = Alert.objects.get_or_create(
                idempotency_key=digest_key,
                defaults={
                    "profile": profile,
                    "kind": Alert.Kind.DIGEST,
                    "recipient_email": recipient,
                    "scheduled_for": local_release,
                },
            )
        counts["alerts_created"] += int(created)
        # Items are immutable once an attempt has started. A retry sends the exact
        # same snapshot; newly discovered matches wait for the next local-day digest.
        if alert.status == Alert.Status.PENDING and alert.attempt_count == 0:
            # Preserve previously queued eligible items, but remove stale activations,
            # expired notices, and items now covered by a successful/queued urgent mail.
            for existing_item in alert.items.select_related("match__notice"):
                existing_match = existing_item.match
                if (
                    not _match_is_current(existing_match, now)
                    or existing_item.created_at < existing_match.matched_at
                    or _has_urgent_delivery_for_activation(existing_match, now)
                ):
                    existing_item.delete()
            for match in digest_matches:
                _, item_created = AlertItem.objects.get_or_create(
                    alert=alert, match=match, defaults={"created_at": now}
                )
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
        alert.items.filter(
            match__status=Match.Status.ACTIVE,
            match__notice__is_active=True,
        ).filter(
            Q(match__notice__response_deadline__isnull=True)
            | Q(match__notice__response_deadline__gt=timezone.now())
        ).select_related("match__notice").order_by(
            F("match__notice__response_deadline").asc(nulls_last=True),
            "match__matched_at",
            "match_id",
        )
    )
    if not items:
        raise AlertDeliveryError("Alert has no eligible items.")
    total_items = len(items)
    more_count = max(0, total_items - 25)
    if alert.kind == Alert.Kind.DIGEST:
        items = items[:25]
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
        deadline = notice.source_deadline_label or deadline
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
    more_html = (
        f"<p>{more_count} more opportunities are available on your Brassfern dashboard.</p>"
        if more_count else ""
    )
    more_text = (
        f"\n\n{more_count} more opportunities are available on your Brassfern dashboard."
        if more_count else ""
    )
    html_body = (
        "<div style=\"font-family:Arial,sans-serif;max-width:640px;margin:auto\">"
        "<h2>Brassfern</h2><p>" + html.escape(heading) + "</p><h3>" +
        html.escape(alert.profile.name) + "</h3><ul>" + "".join(rows) +
        "</ul>" + more_html +
        "<p>Review opportunities and deadlines on SAM.gov before submitting.</p>" +
        unsubscribe_html + "</div>"
    )
    text_body = f"Brassfern\n{heading}\nProfile: {alert.profile.name}\n\n" + "\n\n".join(text_rows) + more_text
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

            alert_items = list(alert.items.select_related("match__notice"))
            eligible_items = [
                item for item in alert_items
                if _match_is_current(item.match, now)
            ]
            if alert.kind == Alert.Kind.URGENT:
                urgent_plan = _active_plan(user) in {
                    Subscription.Plan.PRO, Subscription.Plan.AGENCY
                }
                if (
                    not urgent_plan
                    or len(eligible_items) != 1
                    or eligible_items[0].created_at < eligible_items[0].match.matched_at
                    or not _urgent_deadline_eligible(eligible_items[0].match, now)
                ):
                    alert.status = Alert.Status.CANCELLED
                    alert.last_error = "Urgent alert cancelled because the plan or 48-hour deadline rule is no longer satisfied."
                    alert.save(update_fields=["status", "last_error", "updated_at"])
                    counts["skipped"] += 1
                    continue
            else:
                eligible_ids = {item.pk for item in eligible_items}
                stale_ids = [item.pk for item in alert_items if item.pk not in eligible_ids]
                if stale_ids:
                    alert.items.filter(pk__in=stale_ids).delete()
                if not eligible_items:
                    alert.status = Alert.Status.CANCELLED
                    alert.last_error = "Delivery cancelled because no active, unexpired matches remain."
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
