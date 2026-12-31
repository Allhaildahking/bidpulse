from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.core import signing
from django.core.signing import BadSignature, SignatureExpired
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.db import connection
from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_http_methods

from core.backfill import queue_profile_backfill
from core.opportunities import group_listings, ordered_notice_matches_queryset
from core.forms import AccountSettingsForm, ClientProfileForm, ProfileFilterForm, SignUpForm
from core.models import Alert, ClientProfile, Match, Notice, ProfileBackfillRun, Subscription


def signup(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = SignUpForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            user = form.save()
            Subscription.objects.create(user=user, plan=Subscription.Plan.STARTER)
            profile = ClientProfile.objects.create(user=user, name="My first profile")
            queue_profile_backfill(profile, days=90)
        login(request, user)
        try:
            from core.accounts import send_verification_email
            send_verification_email(user)
            messages.info(request, "Check your inbox to verify your email. Opportunity alerts stay off until verification.")
        except Exception:
            messages.warning(request, "Your account is ready, but email verification could not be sent yet. Configure the sender and resend from Settings.")
        messages.success(request, "Your Brassfern account is ready. Your first profile is being matched against recent notices.")
        return redirect("profile_detail", profile_id=profile.pk)
    return render(request, "core/signup.html", {"form": form})


@login_required
def dashboard(request):
    if request.user.is_staff:
        return redirect("owner_home")
    profiles = ClientProfile.objects.filter(
        user=request.user, archived_at__isnull=True
    ).annotate(
        filter_total=Count("filters", distinct=True),
        match_total=Count("matches", filter=Q(matches__status=Match.Status.ACTIVE), distinct=True),
    ).order_by("name", "id")
    active_profiles = ClientProfile.objects.filter(
        user=request.user, is_active=True, archived_at__isnull=True
    )
    active_match_queryset = Match.objects.filter(
        profile__in=active_profiles, status=Match.Status.ACTIVE
    ).select_related("profile", "notice")
    unique_active_matches = ordered_notice_matches_queryset(active_match_queryset)
    listings = group_listings(unique_active_matches)
    active_matches = listings[:25]
    now = timezone.now()
    closing_soon = sorted(
        (m for m in listings
         if m.soonest.response_deadline and m.soonest.response_deadline > now),
        key=lambda m: (m.soonest.response_deadline, m.notice.sam_notice_id, m.pk),
    )[:10]
    subscription = request.user.subscriptions.filter(
        status__in=[Subscription.Status.TRIALING, Subscription.Status.ACTIVE]
    ).order_by("-created_at").first()
    plan = subscription or Subscription(user=request.user, plan=Subscription.Plan.STARTER)
    context = {
        "profiles": profiles,
        "active_matches": active_matches,
        "closing_soon": closing_soon,
        "active_match_count": len(listings),
        "matched_notice_count": active_match_queryset.count(),
        "profile_count": profiles.count(),
        "profile_limit": plan.profile_limit,
        "plan": plan,
        "pending_alerts": Alert.objects.filter(
            profile__in=active_profiles, status=Alert.Status.PENDING
        ).count(),
        "backfills": ProfileBackfillRun.objects.filter(
            profile__user=request.user
        ).order_by("-created_at")[:5],
    }
    return render(request, "core/dashboard.html", context)


@login_required
def profile_create(request):
    form = ClientProfileForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        profile = form.save(commit=False)
        profile.user = request.user
        try:
            with transaction.atomic():
                profile.save()
                queue_profile_backfill(profile, days=90)
        except ValidationError as exc:
            form.add_error(None, exc)
        except IntegrityError:
            form.add_error("name", "A profile with this name already exists.")
        else:
            messages.success(request, "Profile created. Recent notices are being checked.")
            return redirect("profile_detail", profile_id=profile.pk)
    return render(request, "core/profile_form.html", {"form": form, "heading": "Create a profile"})


@login_required
def profile_detail(request, profile_id):
    profile = get_object_or_404(
        ClientProfile, pk=profile_id, user=request.user, archived_at__isnull=True
    )
    filter_form = ProfileFilterForm(profile=profile)
    if request.method == "POST" and request.POST.get("action") == "add_filter":
        filter_form = ProfileFilterForm(request.POST, profile=profile)
        if filter_form.is_valid():
            item = filter_form.save(commit=False)
            item.profile = profile
            try:
                with transaction.atomic():
                    item.save()
                    queue_profile_backfill(profile, days=90)
            except ValidationError as exc:
                filter_form.add_error(None, exc)
            except IntegrityError:
                filter_form.add_error("value", "This filter already exists for this profile.")
            else:
                messages.success(request, "Filter saved. Recent notices are being rechecked.")
                return redirect("profile_detail", profile_id=profile.pk)
    active_match_queryset = Match.objects.filter(
        profile=profile, status=Match.Status.ACTIVE
    ).select_related("notice")
    unique_matches = ordered_notice_matches_queryset(active_match_queryset)
    listings = group_listings(unique_matches)
    matches = listings[:100]
    backfill = profile.backfill_runs.first()
    last_successful_backfill = profile.backfill_runs.filter(
        status=ProfileBackfillRun.Status.SUCCEEDED
    ).first()
    return render(request, "core/profile_detail.html", {
        "profile": profile, "filter_form": filter_form, "matches": matches,
        "matched_notice_count": active_match_queryset.count(),
        "notice_count": len(listings), "backfill": backfill,
        "last_successful_backfill": last_successful_backfill,
    })


@login_required
@require_POST
def profile_backfill_retry(request, profile_id):
    profile = get_object_or_404(
        ClientProfile, pk=profile_id, user=request.user, archived_at__isnull=True
    )
    latest = profile.backfill_runs.first()
    if not latest or not latest.can_retry:
        messages.error(request, "There is no failed backfill to retry.")
        return redirect("profile_detail", profile_id=profile.pk)
    run = queue_profile_backfill(profile, days=90)
    if run.status in {
        ProfileBackfillRun.Status.QUEUED,
        ProfileBackfillRun.Status.RUNNING,
        ProfileBackfillRun.Status.PARTIAL,
    }:
        messages.success(request, "A new 90-day backfill check has been queued.")
    else:
        messages.info(request, "An active 90-day backfill check already exists.")
    return redirect("profile_detail", profile_id=profile.pk)


@login_required
def profile_edit(request, profile_id):
    profile = get_object_or_404(ClientProfile, pk=profile_id, user=request.user, archived_at__isnull=True)
    was_active = profile.is_active
    form = ClientProfileForm(request.POST or None, instance=profile, user=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                form.save()
                if profile.is_active and not was_active:
                    queue_profile_backfill(profile, days=90)
        except IntegrityError:
            form.add_error("name", "A profile with this name already exists.")
        else:
            messages.success(request, "Profile updated.")
            return redirect("profile_detail", profile_id=profile.pk)
    return render(request, "core/profile_form.html", {"form": form, "heading": "Edit profile"})


@login_required
@require_POST
def profile_archive(request, profile_id):
    profile = get_object_or_404(ClientProfile, pk=profile_id, user=request.user, archived_at__isnull=True)
    profile.archived_at = timezone.now()
    profile.is_active = False
    profile.save(update_fields=["archived_at", "is_active", "updated_at"])
    messages.success(request, "Profile archived. Its history has been retained.")
    return redirect("dashboard")


@login_required
@require_POST
def filter_delete(request, profile_id, filter_id):
    profile = get_object_or_404(ClientProfile, pk=profile_id, user=request.user)
    get_object_or_404(profile.filters, pk=filter_id).delete()
    queue_profile_backfill(profile, days=90)
    messages.success(request, "Filter removed. Recent notices are being rechecked.")
    return redirect("profile_detail", profile_id=profile.pk)


@login_required
def account_settings(request):
    # ModelForm validation mutates its instance before is_valid() returns.
    # Read the persisted address first so verification is cleared on a real change.
    previous_email = request.user.email
    form = AccountSettingsForm(request.POST or None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        # Save the address and clear its verification in one transaction. A worker
        # must never observe a new address with the old address's verified status.
        with transaction.atomic():
            user = form.save(commit=False)
            if user.email.casefold() != previous_email.casefold():
                user.email_verified_at = None
            user.save()
            form.save_m2m()
        messages.success(request, "Account settings updated.")
        if user.email and not user.email_verified_at:
            messages.info(request, "Verify your email before opportunity alerts can be sent.")
        return redirect("account_settings")
    return render(request, "core/account_settings.html", {"form": form})


@login_required
@require_POST
def account_delete(request):
    # Keep deletion explicit and require the user to re-enter their password.
    password = request.POST.get("password", "")
    if not request.user.check_password(password):
        messages.error(request, "Password did not match. Account was not deleted.")
        return redirect("account_settings")
    user = request.user
    from django.contrib.auth import logout
    from core.models import AlertItem
    # Delete the account-owned graph atomically; shared SAM.gov notices remain.
    with transaction.atomic():
        AlertItem.objects.filter(match__profile__user=user).delete()
        Alert.objects.filter(profile__user=user).delete()
        Match.objects.filter(profile__user=user).delete()
        ProfileBackfillRun.objects.filter(profile__user=user).delete()
        ClientProfile.objects.filter(user=user).delete()
        Subscription.objects.filter(user=user).delete()
        user.delete()
    logout(request)
    return redirect("signup")


@require_http_methods(["GET", "POST"])
def unsubscribe(request, token):
    try:
        payload = signing.loads(
            token, salt="bidpulse.email.unsubscribe", max_age=365 * 24 * 60 * 60
        )
    except (BadSignature, SignatureExpired):
        return HttpResponseBadRequest("This unsubscribe link is invalid or expired.")
    user_id = payload.get("uid")
    from core.models import User
    user = User.objects.filter(pk=user_id).first()
    if not user:
        return render(request, "core/unsubscribed.html")
    if request.method == "POST":
        user.email_notifications_enabled = False
        user.save(update_fields=["email_notifications_enabled"])
        return render(request, "core/unsubscribed.html")
    return render(request, "core/unsubscribe_confirm.html", {"token": token})

@csrf_exempt
@require_POST
def unsubscribe_one_click(request, token):
    """RFC 8058 endpoint; the signed token is the bearer authorization."""
    if request.POST.get("List-Unsubscribe") != "One-Click":
        return HttpResponseBadRequest("Invalid one-click unsubscribe request.")
    try:
        payload = signing.loads(
            token, salt="bidpulse.email.unsubscribe", max_age=365 * 24 * 60 * 60
        )
    except (BadSignature, SignatureExpired):
        return HttpResponseBadRequest("This unsubscribe link is invalid or expired.")

    from core.models import User

    user = User.objects.filter(pk=payload.get("uid")).first()
    if user and user.email_notifications_enabled:
        user.email_notifications_enabled = False
        user.save(update_fields=["email_notifications_enabled"])
    # Do not reveal whether the account still exists to the mail provider.
    return HttpResponse(status=204)


@login_required
@require_POST
def resend_verification(request):
    if request.user.email_verified_at:
        messages.info(request, "Your email is already verified.")
        return redirect("account_settings")
    try:
        from core.accounts import send_verification_email
        send_verification_email(request.user)
    except Exception:
        messages.error(request, "Verification email could not be sent. Check the sender configuration and try again.")
    else:
        messages.success(request, "Verification email sent. Check your inbox.")
    return redirect("account_settings")


def legal_page(request, name):
    """Privacy policy and terms, readable without an account."""
    return render(request, f"core/{name}.html", {"contact_email": settings.BRASSFERN_CONTACT_EMAIL})


def healthz(request):
    try:
        connection.ensure_connection()
    except Exception:
        return JsonResponse({"status": "unhealthy"}, status=503)
    return JsonResponse({"status": "ok"})
