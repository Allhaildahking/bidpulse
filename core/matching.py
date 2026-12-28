import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from core.models import ClientProfile, Match, Notice, ProfileFilter
from core.notice_data import SUPPORTED_TYPES


def normalize_exact(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value or "")
    return " ".join(normalized.split()).casefold()


def phrase_matches(text: str, phrase: str) -> bool:
    phrase = " ".join((phrase or "").split())
    if not phrase:
        return False
    escaped = r"\s+".join(re.escape(part) for part in phrase.split())
    return re.search(rf"(?<!\w){escaped}(?!\w)", text or "", flags=re.IGNORECASE | re.UNICODE) is not None


@dataclass(frozen=True)
class MatchEvaluation:
    matched: bool
    reason: str


def _local_deadline(notice, profile):
    if not notice.response_deadline:
        return None
    if notice.deadline_text and (notice.deadline_date_only or notice.deadline_timezone_missing):
        return date.fromisoformat(notice.deadline_text[:10])
    return timezone.localtime(notice.response_deadline, ZoneInfo(profile.user.timezone or "America/New_York")).date()


def evaluate_profile_notice(profile, notice, now=None):
    """Different filter groups are ANDed; values within a group are ORed."""
    now = now or timezone.now()
    grouped = {}
    for item in profile.filters.all():
        grouped.setdefault(item.filter_type, []).append(item.value)

    if not profile.is_active or profile.archived_at:
        return MatchEvaluation(False, "profile_inactive")
    positive_types = {
        ProfileFilter.FilterType.INCLUDE_KEYWORD,
        ProfileFilter.FilterType.NAICS,
        ProfileFilter.FilterType.AGENCY,
    }
    if not any(grouped.get(filter_type) for filter_type in positive_types):
        return MatchEvaluation(False, "positive_filter_required")
    if not notice.is_active:
        return MatchEvaluation(False, "notice_inactive")
    if notice.notice_type.strip().casefold() not in SUPPORTED_TYPES:
        return MatchEvaluation(False, "unsupported_notice_type")
    if notice.deadline_status == Notice.DeadlineStatus.INVALID:
        return MatchEvaluation(False, "invalid_deadline")
    if notice.response_deadline and notice.response_deadline <= now:
        return MatchEvaluation(False, "expired")

    naics = grouped.get(ProfileFilter.FilterType.NAICS, [])
    if naics and notice.naics_code not in naics:
        return MatchEvaluation(False, "naics_mismatch")
    agencies = grouped.get(ProfileFilter.FilterType.AGENCY, [])
    agency_path = [normalize_exact(part) for part in (notice.agency_name or "").split(".") if normalize_exact(part)]
    if agencies and not any(
        normalize_exact(value) == normalize_exact(notice.agency_name)
        or normalize_exact(value) in agency_path
        for value in agencies
    ):
        return MatchEvaluation(False, "agency_mismatch")

    lower = grouped.get(ProfileFilter.FilterType.DEADLINE_FROM, [])
    upper = grouped.get(ProfileFilter.FilterType.DEADLINE_TO, [])
    if lower or upper:
        deadline = _local_deadline(notice, profile)
        if deadline is None:
            return MatchEvaluation(False, "deadline_missing")
        if lower and deadline < date.fromisoformat(lower[0]):
            return MatchEvaluation(False, "deadline_before_range")
        if upper and deadline > date.fromisoformat(upper[0]):
            return MatchEvaluation(False, "deadline_after_range")

    searchable = " ".join((notice.title or "", notice.agency_name or "", notice.solicitation_number or "", notice.description or ""))
    excluded = grouped.get(ProfileFilter.FilterType.EXCLUDE_KEYWORD, [])
    if any(phrase_matches(searchable, term) for term in excluded):
        return MatchEvaluation(False, "excluded_keyword")
    included = grouped.get(ProfileFilter.FilterType.INCLUDE_KEYWORD, [])
    if included and not any(phrase_matches(searchable, term) for term in included):
        return MatchEvaluation(False, "included_keyword_missing")
    return MatchEvaluation(True, "matched")


@transaction.atomic
def evaluate_and_sync_match(profile, notice, now=None, *, historical=False):
    now = now or timezone.now()
    evaluation = evaluate_profile_notice(profile, notice, now=now)
    match = Match.objects.select_for_update().filter(profile=profile, notice=notice).first()
    if evaluation.matched:
        if match:
            if match.status != Match.Status.ACTIVE:
                match.status = Match.Status.ACTIVE
                match.matched_at = now
                match.alerts_suppressed = False
                match.digest_only = historical
            match.last_evaluated_at = now
            match.save(update_fields=[
                "status", "matched_at", "alerts_suppressed", "digest_only", "last_evaluated_at", "updated_at"])
            return match, evaluation
        return Match.objects.create(
            profile=profile, notice=notice, matched_at=now, last_evaluated_at=now,
            digest_only=historical,
        ), evaluation

    if match:
        match.status = {
            "expired": Match.Status.EXPIRED,
            "notice_inactive": Match.Status.WITHDRAWN,
            "invalid_deadline": Match.Status.INVALID_NOTICE,
        }.get(evaluation.reason, Match.Status.NO_LONGER_MATCHES)
        match.last_evaluated_at = now
        match.save(update_fields=["status", "last_evaluated_at", "updated_at"])
    return match, evaluation


def evaluate_notice_against_active_profiles(notice, now=None):
    counts = {"evaluated": 0, "created": 0, "active": 0}
    profiles = ClientProfile.objects.filter(is_active=True, archived_at__isnull=True).select_related("user").prefetch_related("filters")
    matched_before = set(Match.objects.filter(notice=notice).values_list("profile_id", flat=True))
    for profile in profiles.iterator(chunk_size=200):
        existed = profile.pk in matched_before
        # Nothing to create or update: skip without touching the database.
        if not existed and not evaluate_profile_notice(profile, notice, now=now).matched:
            counts["evaluated"] += 1
            continue
        match, result = evaluate_and_sync_match(profile, notice, now=now)
        counts["evaluated"] += 1
        if result.matched:
            counts["active"] += 1
            counts["created"] += int(not existed)
    return counts


def reevaluate_profile_matches(profile, now=None):
    """Re-evaluate every stored match after a profile's filters change, preserving history."""
    now = now or timezone.now()
    existing_matches = Match.objects.filter(profile=profile).select_related("notice")
    counts = {"evaluated": 0, "active": 0, "inactive": 0}
    for match in existing_matches.iterator(chunk_size=200):
        _, result = evaluate_and_sync_match(profile, match.notice, now=now, historical=True)
        counts["evaluated"] += 1
        counts["active" if result.matched else "inactive"] += 1
    return counts
