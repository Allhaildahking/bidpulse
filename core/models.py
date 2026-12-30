from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models, transaction
from django.db.models import Q
from django.db.models.functions import Lower
from django.core.exceptions import ValidationError
from django.utils import timezone

from core.notice_data import timezone_stated
from django.utils.dateparse import parse_date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import re
import unicodedata


def validate_timezone(value):
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValidationError("Enter a valid IANA timezone, such as America/New_York.")


class User(AbstractUser):
    class Meta:
        verbose_name = "user"
        verbose_name_plural = "users"
        constraints = [
            models.UniqueConstraint(
                Lower("email"), condition=~Q(email=""), name="unique_user_email_case_insensitive"
            ),
        ]

    timezone = models.CharField(
        max_length=64, default="America/New_York", validators=[validate_timezone]
    )

    def clean(self):
        super().clean()
        validate_timezone(self.timezone)

    def save(self, *args, **kwargs):
        validate_timezone(self.timezone)
        return super().save(*args, **kwargs)

    notification_email = models.EmailField(blank=True)
    email_notifications_enabled = models.BooleanField(default=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.email or self.username


class Subscription(models.Model):
    class Plan(models.TextChoices):
        STARTER = "starter", "Starter"
        PRO = "pro", "Pro"
        AGENCY = "agency", "Agency"

    class Status(models.TextChoices):
        TRIALING = "trialing", "Trialing"
        ACTIVE = "active", "Active"
        PAST_DUE = "past_due", "Past due"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="subscriptions")
    plan = models.CharField(max_length=16, choices=Plan.choices, default=Plan.STARTER)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.TRIALING)
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    provider = models.CharField(max_length=32, blank=True)
    provider_customer_id = models.CharField(max_length=128, blank=True)
    provider_subscription_id = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user"],
                condition=Q(status__in=["trialing", "active", "past_due"]),
                name="one_current_subscription_per_user",
            ),
        ]

    @property
    def profile_limit(self):
        return {self.Plan.STARTER: 3, self.Plan.PRO: 15, self.Plan.AGENCY: 50}[self.plan]

    @property
    def urgent_alerts_enabled(self):
        return self.plan in {self.Plan.PRO, self.Plan.AGENCY} and self.status in {
            self.Status.TRIALING, self.Status.ACTIVE
        }

    def __str__(self):
        return f"{self.user_id}: {self.plan} ({self.status})"


class ClientProfile(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="client_profiles")
    name = models.CharField(max_length=160)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "name"],
                condition=Q(archived_at__isnull=True),
                name="unique_unarchived_profile_name_per_user",
            ),
        ]

    def save(self, *args, **kwargs):
        # Serialize profile creation per user so concurrent requests cannot exceed the plan cap.
        with transaction.atomic():
            if self.user_id and self.archived_at is None:
                User.objects.select_for_update().only("pk").get(pk=self.user_id)
                existing = None
                if self.pk:
                    existing = ClientProfile.objects.filter(pk=self.pk).values(
                        "user_id", "archived_at"
                    ).first()
                needs_limit_check = (
                    existing is None
                    or existing["user_id"] != self.user_id
                    or existing["archived_at"] is not None
                )
                if needs_limit_check:
                    subscription = Subscription.objects.filter(
                        user_id=self.user_id,
                        status__in=[Subscription.Status.TRIALING, Subscription.Status.ACTIVE],
                    ).order_by("-created_at").first()
                    limit = subscription.profile_limit if subscription else 3
                    current_count = ClientProfile.objects.filter(
                        user_id=self.user_id, archived_at__isnull=True
                    ).exclude(pk=self.pk).count()
                    if current_count >= limit:
                        raise ValidationError(
                            f"Your current plan allows {limit} unarchived client profiles."
                        )
            return super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class ProfileFilter(models.Model):
    class FilterType(models.TextChoices):
        NAICS = "naics", "NAICS"
        AGENCY = "agency", "Agency"
        INCLUDE_KEYWORD = "include_keyword", "Include keyword"
        EXCLUDE_KEYWORD = "exclude_keyword", "Exclude keyword"
        DEADLINE_FROM = "deadline_from", "Deadline from"
        DEADLINE_TO = "deadline_to", "Deadline to"

    profile = models.ForeignKey(ClientProfile, on_delete=models.CASCADE, related_name="filters")
    filter_type = models.CharField(max_length=24, choices=FilterType.choices)
    value = models.CharField(max_length=255)
    normalized_value = models.CharField(max_length=255, editable=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["filter_type", "normalized_value"]
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "filter_type", "normalized_value"],
                name="unique_normalized_profile_filter",
            ),
            models.UniqueConstraint(
                fields=["profile", "filter_type"],
                condition=Q(filter_type__in=["deadline_from", "deadline_to"]),
                name="one_deadline_bound_per_profile",
            ),
        ]
        indexes = [
            models.Index(fields=["profile", "filter_type"]),
            models.Index(fields=["filter_type", "normalized_value"]),
        ]

    def clean(self):
        super().clean()
        value = " ".join((self.value or "").split())
        if not value:
            raise ValidationError({"value": "This filter value cannot be empty."})
        self.value = value
        self.normalized_value = unicodedata.normalize("NFKC", value).casefold()
        if self.filter_type == self.FilterType.NAICS and not re.fullmatch(r"\d{6}", value):
            raise ValidationError({"value": "NAICS filters must contain exactly six digits."})
        if self.filter_type in {self.FilterType.DEADLINE_FROM, self.FilterType.DEADLINE_TO}:
            try:
                parsed = parse_date(value)
            except (TypeError, ValueError, OverflowError):
                parsed = None
            if parsed is None:
                raise ValidationError({"value": "Deadline filters must use a real date in YYYY-MM-DD format."})
            other_type = (
                self.FilterType.DEADLINE_TO
                if self.filter_type == self.FilterType.DEADLINE_FROM
                else self.FilterType.DEADLINE_FROM
            )
            other = self.profile.filters.filter(filter_type=other_type).exclude(pk=self.pk).first()
            if other and other.value:
                try:
                    other_date = parse_date(other.value)
                except (TypeError, ValueError, OverflowError):
                    other_date = None
                if other_date:
                    invalid = (
                        self.filter_type == self.FilterType.DEADLINE_FROM and parsed > other_date
                    ) or (
                        self.filter_type == self.FilterType.DEADLINE_TO and parsed < other_date
                    )
                    if invalid:
                        raise ValidationError({"value": "Deadline start must not be after deadline end."})

    def save(self, *args, **kwargs):
        value = " ".join((self.value or "").split())
        self.value = value
        self.normalized_value = unicodedata.normalize("NFKC", value).casefold()
        # Django does not call model validation automatically on save().
        self.clean_fields()
        self.clean()
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.profile_id}: {self.filter_type}={self.value}"


class Notice(models.Model):
    class DeadlineStatus(models.TextChoices):
        UNKNOWN = "unknown", "Unknown"
        VALID = "valid", "Valid"
        MISSING = "missing", "Missing"
        INVALID = "invalid", "Invalid"

    sam_notice_id = models.CharField(max_length=64, unique=True)
    solicitation_number = models.CharField(max_length=128, blank=True)
    title = models.TextField()
    agency_name = models.CharField(max_length=512, blank=True)
    notice_type = models.CharField(max_length=32, blank=True)
    base_type = models.CharField(max_length=64, blank=True)
    posted_date = models.DateField(null=True, blank=True)
    response_deadline = models.DateTimeField(null=True, blank=True)
    naics_code = models.CharField(max_length=16, blank=True)
    is_active = models.BooleanField(default=True)
    ui_link = models.URLField(max_length=2048, blank=True)
    description_url = models.URLField(max_length=2048, blank=True)
    set_aside = models.CharField(max_length=128, blank=True)
    description = models.TextField(blank=True, db_default="")
    deadline_text = models.CharField(max_length=64, blank=True, db_default="")
    urgent_deadline = models.DateTimeField(null=True, blank=True)
    api_seen_at = models.DateTimeField(null=True, blank=True)
    set_aside_code = models.CharField(max_length=32, blank=True)
    deadline_status = models.CharField(
        max_length=12, choices=DeadlineStatus.choices, default=DeadlineStatus.UNKNOWN
    )
    latest_payload = models.JSONField(default=dict, blank=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    source_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["posted_date"]),
            models.Index(fields=["response_deadline"]),
            models.Index(fields=["naics_code"]),
            models.Index(fields=["is_active", "notice_type"]),
        ]

    def __str__(self):
        return f"{self.sam_notice_id}: {self.title[:80]}"

    @property
    def source_deadline_label(self):
        """The source's own wording when it gave no timezone, otherwise empty."""
        if self.deadline_date_only:
            return self.deadline_text
        if self.deadline_timezone_missing:
            return f"{self.deadline_text.replace('T', ' ')} (timezone not stated)"
        return ""

    @property
    def time_left(self):
        """Whole days until the stored deadline, for scanning lists."""
        if not self.response_deadline:
            return {"state": "none", "figure": "?", "label": "no date"}
        remaining = self.response_deadline - timezone.now()
        if remaining.total_seconds() <= 0:
            return {"state": "closed", "figure": "Closed", "label": ""}
        days = remaining.days
        return {
            "state": "urgent" if days < 7 else "open",
            "figure": str(days) if days else "<1",
            "label": "day left" if days <= 1 else "days left",
        }

    @property
    def deadline_display(self):
        """Render the source deadline without silently changing its timezone."""
        text = (self.deadline_text or "").strip()
        if not text:
            if not self.response_deadline:
                return "Not provided"
            instant = self.response_deadline.astimezone(dt_timezone.utc)
            hour = int(instant.strftime("%I"))
            return (
                f"{instant.strftime('%b %d, %Y')} · {hour}:{instant.strftime('%M %p')} "
                "(UTC-normalized; original source timezone unavailable)"
            )
        if len(text) == 10:
            parsed_date = parse_date(text)
            return parsed_date.strftime("%b %d, %Y") if parsed_date else text
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return f"{text} (verify on SAM.gov)"
        hour = int(parsed.strftime("%I"))
        clock = f"{hour}:{parsed.strftime('%M %p')}"
        date_label = parsed.strftime("%b %d, %Y")
        offset = parsed.utcoffset()
        if offset is None:
            zone_label = "timezone not stated"
        else:
            seconds = int(offset.total_seconds())
            if seconds == 0:
                zone_label = "UTC"
            else:
                sign = "+" if seconds > 0 else "−"
                hours, remainder = divmod(abs(seconds), 3600)
                zone_label = f"UTC{sign}{hours:02d}:{remainder // 60:02d}"
        return f"{date_label} · {clock} ({zone_label})"

    @property
    def deadline_timezone_missing(self):
        return len(self.deadline_text) > 10 and not timezone_stated(self.deadline_text)

    @property
    def deadline_date_only(self):
        return len(self.deadline_text) == 10


class NoticeVersion(models.Model):
    notice = models.ForeignKey(Notice, on_delete=models.PROTECT, related_name="versions")
    fingerprint = models.CharField(max_length=64)
    material_data = models.JSONField(default=dict)
    raw_payload = models.JSONField(default=dict)
    observed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-observed_at", "-id"]
        constraints = [
            models.UniqueConstraint(fields=["notice", "fingerprint"], name="unique_notice_material_version"),
        ]
        indexes = [models.Index(fields=["notice", "-observed_at"])]

    def __str__(self):
        return f"{self.notice_id}@{self.fingerprint[:12]}"


class Match(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        EXPIRED = "expired", "Expired"
        WITHDRAWN = "withdrawn", "Withdrawn"
        NO_LONGER_MATCHES = "no_longer_matches", "No longer matches"
        INVALID_NOTICE = "invalid_notice", "Invalid notice"

    profile = models.ForeignKey(ClientProfile, on_delete=models.PROTECT, related_name="matches")
    notice = models.ForeignKey(Notice, on_delete=models.PROTECT, related_name="matches")
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.ACTIVE)
    matched_at = models.DateTimeField(default=timezone.now)
    # History found by the first file import: shown on the dashboard, never emailed.
    alerts_suppressed = models.BooleanField(default=False, db_default=False)
    # Found in stored history: daily summary only, no separate urgent email.
    digest_only = models.BooleanField(default=False, db_default=False)
    last_evaluated_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["profile", "notice"], name="unique_profile_notice_match"),
        ]
        indexes = [
            models.Index(fields=["profile", "status", "-matched_at"]),
            models.Index(fields=["notice", "status"]),
        ]

    def __str__(self):
        return f"profile={self.profile_id}, notice={self.notice_id}, {self.status}"


class Alert(models.Model):
    class Kind(models.TextChoices):
        DIGEST = "digest", "Digest"
        URGENT = "urgent", "Urgent"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    profile = models.ForeignKey(ClientProfile, on_delete=models.PROTECT, related_name="alerts")
    kind = models.CharField(max_length=12, choices=Kind.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    idempotency_key = models.CharField(max_length=255, unique=True)
    recipient_email = models.EmailField()
    scheduled_for = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    attempt_count = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["status", "scheduled_for"])]

    def __str__(self):
        return f"{self.kind}:{self.idempotency_key}"


class AlertItem(models.Model):
    alert = models.ForeignKey(Alert, on_delete=models.CASCADE, related_name="items")
    match = models.ForeignKey(Match, on_delete=models.PROTECT, related_name="alert_items")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["alert", "match"], name="unique_match_per_alert"),
        ]

    def __str__(self):
        return f"alert={self.alert_id}, match={self.match_id}"


class IngestionRun(models.Model):
    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        PARTIAL = "partial", "Partial"
        FAILED = "failed", "Failed"

    feed_key = models.CharField(max_length=64, default="sam_opportunities_p_o_k")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.RUNNING)
    posted_from = models.DateField()
    posted_to = models.DateField()
    total_records_reported = models.PositiveIntegerField(default=0)
    records_seen = models.PositiveIntegerField(default=0)
    notices_created = models.PositiveIntegerField(default=0)
    notices_updated = models.PositiveIntegerField(default=0)
    pages_fetched = models.PositiveIntegerField(default=0)
    error_detail = models.TextField(blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.feed_key} {self.started_at:%Y-%m-%d %H:%M} ({self.status})"


class ProfileBackfillRun(models.Model):
    class Status(models.TextChoices):
        QUEUED = "queued", "Queued"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        PARTIAL = "partial", "Partial"
        FAILED = "failed", "Failed"
        SUPERSEDED = "superseded", "Superseded"

    profile = models.ForeignKey(ClientProfile, on_delete=models.PROTECT, related_name="backfill_runs")
    posted_from = models.DateField()
    posted_to = models.DateField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.QUEUED)
    records_evaluated = models.PositiveIntegerField(default=0)
    matches_created = models.PositiveIntegerField(default=0)
    last_notice_posted_date = models.DateField(null=True, blank=True)
    last_notice_pk = models.PositiveBigIntegerField(null=True, blank=True)
    error_detail = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    @property
    def display_status(self):
        if (
            self.status == self.Status.FAILED
            and self.error_detail.startswith("Superseded by an earlier active backfill")
        ):
            return "Superseded"
        return self.get_status_display()

    @property
    def can_retry(self):
        return self.status == self.Status.FAILED and self.display_status == "Failed"


class PollingState(models.Model):
    feed_key = models.CharField(max_length=64, unique=True)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    next_poll_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    # Resumable zero-based SAM.gov page index for the current polling window.
    window_posted_from = models.DateField(null=True, blank=True)
    window_posted_to = models.DateField(null=True, blank=True)
    next_offset = models.PositiveIntegerField(default=0)
    window_page_size = models.PositiveIntegerField(null=True, blank=True)
    initial_backfill_complete = models.BooleanField(default=False)
    catchup_required = models.BooleanField(default=False)
    last_error = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.feed_key


class RateLimitBucket(models.Model):
    """Persistent fixed-window counter; keys are HMACs, never raw IPs or identifiers."""

    key_hash = models.CharField(max_length=64, unique=True)
    window_started_at = models.DateTimeField()
    attempts = models.PositiveIntegerField(default=0)
    blocked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["updated_at"], name="core_rlb_updated_idx")]


class ApiRequestBudget(models.Model):
    """SAM.gov requests used per UTC day, shared by every worker."""
    day = models.DateField(unique=True)
    used = models.PositiveIntegerField(default=0)

    def __str__(self):
        return f"{self.day}: {self.used}"


class Feedback(models.Model):
    """A customer's message to the owner, with at most one reply."""

    class Kind(models.TextChoices):
        COMPLAINT = "complaint", "Something is wrong"
        IDEA = "idea", "Idea or request"
        QUESTION = "question", "Question"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="feedback")
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.QUESTION)
    message = models.TextField(max_length=2000)
    reply = models.TextField(max_length=2000, blank=True)
    replied_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
