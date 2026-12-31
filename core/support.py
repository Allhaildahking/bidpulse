"""Customer feedback, and the owner's page for reading and answering it."""
import hashlib
from datetime import timedelta
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.mail import send_mail
from django.db.models import Count, F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.forms import FeedbackForm, ReplyForm
from core.accounts import send_verification_email
from core.models import (
    Alert, ApiRequestBudget, ClientProfile, Feedback, PollingState, RateLimitBucket,
    Subscription, User,
)
from core.sam_csv import FEED_KEY as FILE_FEED
from core.sam_gov import DAILY_REQUEST_LIMIT, FEED_KEY as API_FEED

CURRENT = (
    Subscription.Status.TRIALING, Subscription.Status.ACTIVE, Subscription.Status.PAST_DUE,
)
# How long without a success before the owner page raises a flag. The API sweep
# runs once a day and takes several hours, so allow for a slow one.
STALE_AFTER = {API_FEED: timedelta(hours=36), FILE_FEED: timedelta(hours=36)}


def _health():
    now = timezone.now()
    rows = []
    for key, label in ((API_FEED, "SAM.gov updates"), (FILE_FEED, "Daily file import")):
        state = PollingState.objects.filter(feed_key=key).first()
        last = state.last_success_at if state else None
        failing = bool(state and state.failure_count)
        rows.append({
            "label": label,
            "value": last,
            "ok": bool(last and now - last < STALE_AFTER[key] and not failing),
            "detail": state.last_error[:200] if failing else "",
        })
    budget = ApiRequestBudget.objects.filter(day=now.date()).first()
    used = budget.used if budget else 0
    failed = Alert.objects.filter(status=Alert.Status.FAILED)
    latest = failed.order_by("-updated_at").first()
    waiting = Alert.objects.filter(status=Alert.Status.PENDING).count()
    return {
        "feeds": rows,
        "requests": f"{used} of {DAILY_REQUEST_LIMIT}",
        "waiting": waiting,
        "failed": failed.count(),
        "failure": latest.last_error[:200] if latest else "",
    }


def current_problems():
    """What needs the owner's attention now, as {key: sentence}."""
    health = _health()
    problems = {}
    for feed in health["feeds"]:
        if not feed["ok"]:
            last = feed["value"]
            when = f"last worked {last:%d %b %H:%M} UTC" if last else "has never worked"
            problems[feed["label"]] = f"{feed['label']} {when}. {feed['detail']}".strip()
    failed = Alert.objects.filter(
        status=Alert.Status.FAILED,
        updated_at__gte=timezone.now() - timedelta(days=1),
        profile__user__is_staff=False,
    ).count()
    if failed:
        problems["Customer emails"] = f"Customer alert emails that failed in the last day: {failed}."
    return problems


def notify_owners_of_problems():
    """Email each owner about each problem at most once a day. Returns emails sent."""
    owners = list(User.objects.filter(
        is_staff=True, is_active=True, email_verified_at__isnull=False
    ).values_list("email", flat=True))
    now = timezone.now()
    sent = 0
    for name, text in current_problems().items():
        for address in owners:
            # One record per owner, so a failed send is retried for that owner only.
            key = hashlib.sha256(f"owner-problem:{name}:{address}".encode()).hexdigest()
            if RateLimitBucket.objects.filter(
                key_hash=key, window_started_at__gt=now - timedelta(days=1)
            ).exists():
                continue
            if _send(f"Brassfern problem: {name}", text, address):
                RateLimitBucket.objects.update_or_create(
                    key_hash=key, defaults={"window_started_at": now, "attempts": 1}
                )
                sent += 1
    return sent


def owner_required(view):
    """Staff only. Others get "not found", so the page is not advertised."""
    @wraps(view)
    @login_required
    def wrapped(request, *args, **kwargs):
        if not request.user.is_staff:
            raise Http404
        return view(request, *args, **kwargs)
    return wrapped


def _send(subject, body, address):
    """Send one plain email. A mail problem never loses what was saved."""
    try:
        return send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, [address]) == 1
    except Exception:
        return False


@login_required
def feedback(request):
    form = FeedbackForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        item = form.save(commit=False)
        item.user = request.user
        item.save()
        owners = User.objects.filter(
            is_staff=True, is_active=True, email_verified_at__isnull=False
        ).values_list("email", flat=True)
        for address in owners:
            _send(
                "New Brassfern feedback",
                f"{request.user.username} wrote ({item.get_kind_display()}):\n\n{item.message}",
                address,
            )
        messages.success(request, "Message sent. The reply will show on this page.")
        return redirect("feedback")
    return render(request, "core/feedback.html", {
        "form": form, "items": request.user.feedback.all()[:30],
    })


@owner_required
def owner_home(request):
    week_ago = timezone.now() - timedelta(days=7)
    # Owner accounts are not customers, so they never appear in the numbers.
    users = User.objects.filter(is_staff=False).annotate(
        profile_count=Count(
            "client_profiles", filter=Q(client_profiles__archived_at__isnull=True)
        )
    ).order_by("-date_joined")
    customers = User.objects.filter(is_staff=False, is_active=True)
    # Unanswered first, then newest.
    inbox = Feedback.objects.select_related("user").order_by(
        F("replied_at").asc(nulls_first=True), "-created_at"
    )[:50]
    return render(request, "core/owner.html", {
        "stats": [
            ("Customers", customers.count()),
            ("Verified email", customers.filter(email_verified_at__isnull=False).count()),
            ("New in 7 days", customers.filter(date_joined__gte=week_ago).count()),
            ("Client profiles", ClientProfile.objects.filter(
                archived_at__isnull=True, user__in=customers).count()),
            ("Alerts sent in 7 days", Alert.objects.filter(
                status=Alert.Status.SENT, sent_at__gte=week_ago,
                profile__user__is_staff=False).count()),
            ("Messages waiting", Feedback.objects.filter(replied_at__isnull=True).count()),
        ],
        "inbox": inbox,
        "users": users[:100],
        "health": _health(),
        "problems": current_problems(),
    })


@owner_required
def owner_user(request, user_id):
    person = get_object_or_404(User, pk=user_id)
    current = person.subscriptions.filter(status__in=CURRENT).first()
    return render(request, "core/owner_user.html", {
        "person": person,
        "plan": current.plan if current else Subscription.Plan.STARTER,
        "plans": Subscription.Plan.choices,
        "profiles": person.client_profiles.filter(archived_at__isnull=True),
        "protected": person.is_staff or person.pk == request.user.pk,
    })


@owner_required
@require_POST
def owner_user_action(request, user_id):
    person = get_object_or_404(User, pk=user_id)
    action = request.POST.get("action")
    plan = request.POST.get("plan")
    if action in {"block", "unblock"}:
        # Never lock out yourself or another owner from a web button.
        if person.is_staff or person.pk == request.user.pk:
            messages.error(request, "Owner accounts cannot be blocked here.")
        else:
            person.is_active = action == "unblock"
            person.save(update_fields=["is_active"])
            messages.success(request, "Account unblocked." if person.is_active else "Account blocked.")
    elif action == "verify":
        if person.email_verified_at or not person.email or not person.is_active:
            messages.info(request, "This account does not need a verification email.")
        else:
            try:
                send_verification_email(person)
            except Exception:
                messages.error(request, "The verification email could not be sent.")
            else:
                messages.success(request, "Verification email sent.")
    elif action == "plan" and plan in Subscription.Plan.values:
        current = person.subscriptions.filter(status__in=CURRENT).first()
        if current is None:
            current = Subscription(user=person)
        current.plan = plan
        # A smaller plan would leave extra profiles still getting alerts, so refuse it.
        used = person.client_profiles.filter(archived_at__isnull=True).count()
        if used > current.profile_limit:
            messages.error(
                request,
                f"Plan not changed. This account has {used} client profiles and "
                f"{current.get_plan_display()} allows {current.profile_limit}.",
            )
            return redirect("owner_user", user_id=person.pk)
        current.status = Subscription.Status.ACTIVE
        current.save()
        messages.success(request, f"Plan changed to {current.get_plan_display()}.")
    else:
        messages.error(request, "That action is not available.")
    return redirect("owner_user", user_id=person.pk)


@owner_required
@require_POST
def owner_reply(request, feedback_id):
    item = get_object_or_404(Feedback.objects.select_related("user"), pk=feedback_id)
    form = ReplyForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Write a reply of up to 2,000 characters.")
        return redirect("owner_home")
    item.reply = form.cleaned_data["reply"]
    item.replied_at = timezone.now()
    item.save(update_fields=["reply", "replied_at"])
    sent = bool(item.user.email and item.user.email_verified_at) and _send(
        "Reply from Brassfern",
        f"You wrote:\n{item.message}\n\nOur reply:\n{item.reply}",
        item.user.email,
    )
    if sent:
        messages.success(request, "Reply saved and emailed.")
    else:
        messages.warning(request, "Reply saved, but not emailed. They can read it in the app.")
    return redirect("owner_home")
