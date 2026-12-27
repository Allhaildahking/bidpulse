from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import TestCase
from django.utils import timezone

from core.matching import evaluate_and_sync_match, evaluate_profile_notice
from core.models import ClientProfile, Match, Notice, ProfileFilter, User


class MatchingEngineTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="matcher", email="m@example.com", password="test-pass-123")
        self.profile = ClientProfile.objects.create(user=self.user, name="IT consulting")
        self.notice = Notice.objects.create(
            sam_notice_id="N-1", title="Enterprise IT support", agency_name="Department of Defense",
            notice_type="Solicitation", posted_date="2026-12-20",
            response_deadline=timezone.now() + timedelta(days=20),
            naics_code="541512", deadline_status=Notice.DeadlineStatus.VALID,
        )

    def add_filter(self, kind, value):
        return ProfileFilter.objects.create(profile=self.profile, filter_type=kind, value=value)

    def test_no_filters_cannot_match_supported_active_notice(self):
        result = evaluate_profile_notice(self.profile, self.notice)
        self.assertFalse(result.matched)
        self.assertEqual(result.reason, "positive_filter_required")

    def test_naics_is_exact(self):
        self.add_filter(ProfileFilter.FilterType.NAICS, "541512")
        self.assertTrue(evaluate_profile_notice(self.profile, self.notice).matched)
        self.notice.naics_code = "541511"
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "naics_mismatch")

    def test_agency_is_normalized_exact_not_partial(self):
        self.add_filter(ProfileFilter.FilterType.AGENCY, " department   of defense ")
        self.assertTrue(evaluate_profile_notice(self.profile, self.notice).matched)
        self.notice.agency_name = "Department of Defense Education Activity"
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "agency_mismatch")

    def test_include_keywords_use_or_and_word_boundaries(self):
        self.add_filter(ProfileFilter.FilterType.INCLUDE_KEYWORD, "IT")
        self.notice.title = "Support with procurement"
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "included_keyword_missing")
        self.notice.title = "IT modernization"
        self.assertTrue(evaluate_profile_notice(self.profile, self.notice).matched)

    def test_excluded_keyword_overrides_include(self):
        self.add_filter(ProfileFilter.FilterType.INCLUDE_KEYWORD, "IT")
        self.add_filter(ProfileFilter.FilterType.EXCLUDE_KEYWORD, "modernization")
        self.notice.title = "IT modernization"
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "excluded_keyword")

    def test_deadline_filter_rejects_missing_deadline(self):
        self.add_filter(ProfileFilter.FilterType.INCLUDE_KEYWORD, "IT")
        self.add_filter(ProfileFilter.FilterType.DEADLINE_FROM, "2026-12-01")
        self.notice.response_deadline = None
        self.notice.deadline_status = Notice.DeadlineStatus.MISSING
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "deadline_missing")

    def test_invalid_deadline_never_matches(self):
        self.add_filter(ProfileFilter.FilterType.INCLUDE_KEYWORD, "IT")
        self.notice.deadline_status = Notice.DeadlineStatus.INVALID
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "invalid_deadline")

    def test_unsupported_and_expired_notices_do_not_match(self):
        self.add_filter(ProfileFilter.FilterType.INCLUDE_KEYWORD, "IT")
        self.notice.notice_type = "Award Notice"
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "unsupported_notice_type")
        self.notice.notice_type = "Solicitation"
        self.notice.response_deadline = datetime(2020, 1, 1, tzinfo=dt_timezone.utc)
        self.assertEqual(evaluate_profile_notice(self.profile, self.notice).reason, "expired")

    def test_match_history_is_preserved_when_filters_change(self):
        self.add_filter(ProfileFilter.FilterType.INCLUDE_KEYWORD, "IT")
        match, result = evaluate_and_sync_match(self.profile, self.notice)
        self.assertTrue(result.matched)
        self.add_filter(ProfileFilter.FilterType.NAICS, "999999")
        match.refresh_from_db()
        self.assertEqual(match.status, Match.Status.NO_LONGER_MATCHES)
        existing, result = evaluate_and_sync_match(self.profile, self.notice)
        self.assertEqual(existing.pk, match.pk)
        self.assertEqual(existing.status, Match.Status.NO_LONGER_MATCHES)
        self.assertEqual(Match.objects.count(), 1)

    def test_profile_without_positive_filter_cannot_match(self):
        result = evaluate_profile_notice(self.profile, self.notice)
        self.assertFalse(result.matched)
        self.assertEqual(result.reason, "positive_filter_required")

    def test_agency_filter_matches_a_component_of_sam_parent_path(self):
        self.notice.agency_name = "GENERAL SERVICES ADMINISTRATION.FEDERAL ACQUISITION SERVICE.GSA/FAS CENTER FOR IT SCHEDULE PROG"
        self.add_filter(ProfileFilter.FilterType.AGENCY, "Federal Acquisition Service")
        self.assertTrue(evaluate_profile_notice(self.profile, self.notice).matched)
