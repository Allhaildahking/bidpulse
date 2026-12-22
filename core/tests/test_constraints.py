from django.db import IntegrityError, transaction
from django.test import TestCase

from core.models import (
    Alert,
    AlertItem,
    ClientProfile,
    Match,
    Notice,
    NoticeVersion,
    ProfileFilter,
    Subscription,
    User,
)


class DatabaseConstraintTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="consultant")
        self.profile = ClientProfile.objects.create(user=self.user, name="Client A")
        self.notice = Notice.objects.create(sam_notice_id="SAM-001", title="IT support")
        self.match = Match.objects.create(profile=self.profile, notice=self.notice)
        self.alert = Alert.objects.create(
            profile=self.profile,
            kind=Alert.Kind.DIGEST,
            idempotency_key="digest:1:2026-12-22",
            recipient_email="consultant@example.com",
        )

    def assert_integrity_error(self, operation):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                operation()

    def test_only_one_current_subscription_per_user(self):
        Subscription.objects.create(user=self.user, status=Subscription.Status.ACTIVE)
        self.assert_integrity_error(
            lambda: Subscription.objects.create(user=self.user, status=Subscription.Status.TRIALING)
        )

    def test_profile_filter_normalized_value_is_unique(self):
        ProfileFilter.objects.create(
            profile=self.profile, filter_type=ProfileFilter.FilterType.AGENCY, value="Army"
        )
        self.assert_integrity_error(
            lambda: ProfileFilter.objects.create(
                profile=self.profile, filter_type=ProfileFilter.FilterType.AGENCY, value=" army "
            )
        )

    def test_alert_idempotency_key_is_unique(self):
        self.assert_integrity_error(
            lambda: Alert.objects.create(
                profile=self.profile,
                kind=Alert.Kind.URGENT,
                idempotency_key="digest:1:2026-12-22",
                recipient_email="consultant@example.com",
            )
        )

    def test_match_pair_is_unique(self):
        self.assert_integrity_error(
            lambda: Match.objects.create(profile=self.profile, notice=self.notice)
        )

    def test_notice_version_fingerprint_is_unique_per_notice(self):
        NoticeVersion.objects.create(notice=self.notice, fingerprint="a" * 64)
        self.assert_integrity_error(
            lambda: NoticeVersion.objects.create(notice=self.notice, fingerprint="a" * 64)
        )

    def test_alert_item_pair_is_unique(self):
        AlertItem.objects.create(alert=self.alert, match=self.match)
        self.assert_integrity_error(
            lambda: AlertItem.objects.create(alert=self.alert, match=self.match)
        )
