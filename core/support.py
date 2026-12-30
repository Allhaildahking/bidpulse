"""Customer feedback, and the owner's page for reading and answering it."""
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
from core.models import Alert, ClientProfile, Feedback, User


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
    users = User.objects.annotate(
        profile_count=Count(
            "client_profiles", filter=Q(client_profiles__archived_at__isnull=True)
        )
    ).order_by("-date_joined")
    # Unanswered first, then newest.
    inbox = Feedback.objects.select_related("user").order_by(
        F("replied_at").asc(nulls_first=True), "-created_at"
    )[:50]
    return render(request, "core/owner.html", {
        "stats": [
            ("Users", users.count()),
            ("Verified email", users.filter(email_verified_at__isnull=False).count()),
            ("Joined in 7 days", users.filter(date_joined__gte=week_ago).count()),
            ("Client profiles", ClientProfile.objects.filter(archived_at__isnull=True).count()),
            ("Alerts sent in 7 days", Alert.objects.filter(
                status=Alert.Status.SENT, sent_at__gte=week_ago).count()),
            ("Waiting for a reply", Feedback.objects.filter(replied_at__isnull=True).count()),
        ],
        "inbox": inbox,
        "users": users[:100],
    })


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
