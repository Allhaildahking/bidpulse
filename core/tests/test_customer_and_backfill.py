from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.core import signing

from core.backfill import queue_profile_backfill, run_profile_backfill
from core.models import ClientProfile, Match, Notice, ProfileBackfillRun, ProfileFilter, Subscription, User


class CustomerApplicationTests(TestCase):
    def test_changing_account_email_clears_verification_atomically(self):
        user = User.objects.create_user(
            username="email-change", email="old@example.com",
            password="test-password-123", email_verified_at=timezone.now(),
        )
        self.client.force_login(user)
        response = self.client.post(reverse("account_settings"), {
            "email": "new@example.com",
            "notification_email": "",
            "email_notifications_enabled": "on",
            "timezone": "America/New_York",
        })
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertEqual(user.email, "new@example.com")
        self.assertIsNone(user.email_verified_at)

    def test_signup_creates_starter_account_and_first_profile(self):
        response = self.client.post(reverse("signup"), {
            "username": "consultant",
            "email": "consultant@example.com",
            "timezone": "America/New_York",
            "password1": "A-strong-password-921!",
            "password2": "A-strong-password-921!",
        })
        self.assertEqual(response.status_code, 302)
        user = User.objects.get(username="consultant")
        self.assertTrue(user.subscriptions.filter(plan=Subscription.Plan.STARTER).exists())
        self.assertEqual(user.client_profiles.count(), 1)
        self.assertTrue(ProfileBackfillRun.objects.filter(profile__user=user).exists())
        self.assertIsNone(user.email_verified_at)
        self.assertTrue(self.client.session.get("_auth_user_id"))
        dashboard = self.client.get(reverse("dashboard"))
        self.assertContains(dashboard, "Email verification required")

    def test_duplicate_profile_name_returns_a_form_error(self):
        user = User.objects.create_user(username="duplicate-profile", password="test-password-123")
        ClientProfile.objects.create(user=user, name="Existing client")
        self.client.force_login(user)
        response = self.client.post(reverse("profile_create"), {"name": "Existing client", "description": "", "is_active": "on"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A profile with this name already exists.")
        self.assertEqual(ClientProfile.objects.filter(user=user).count(), 1)

    def test_duplicate_filter_returns_a_form_error(self):
        user = User.objects.create_user(username="duplicate-filter", password="test-password-123")
        profile = ClientProfile.objects.create(user=user, name="Filter client")
        ProfileFilter.objects.create(profile=profile, filter_type=ProfileFilter.FilterType.INCLUDE_KEYWORD, value="IT support")
        self.client.force_login(user)
        response = self.client.post(reverse("profile_detail", args=[profile.pk]), {
            "action": "add_filter", "filter_type": ProfileFilter.FilterType.INCLUDE_KEYWORD,
            "value": "  IT   SUPPORT  ",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This filter already exists for this profile.")
        self.assertEqual(profile.filters.count(), 1)

    def test_dashboard_requires_authentication(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)

    def test_user_cannot_open_another_users_profile(self):
        owner = User.objects.create_user(username="owner", password="test-password-123")
        other = User.objects.create_user(username="other", password="test-password-123")
        profile = ClientProfile.objects.create(user=owner, name="Private client")
        self.client.force_login(other)
        response = self.client.get(reverse("profile_detail", args=[profile.pk]))
        self.assertEqual(response.status_code, 404)

    def test_account_deletion_removes_private_rows_and_keeps_shared_notice(self):
        user = User.objects.create_user(username="delete-me", password="test-password-123")
        profile = ClientProfile.objects.create(user=user, name="Client")
        notice = Notice.objects.create(
            sam_notice_id="SHARED-1", title="Public notice", notice_type="Solicitation",
            posted_date=timezone.now().date(), response_deadline=timezone.now() + timedelta(days=10),
        )
        Match.objects.create(profile=profile, notice=notice)
        Subscription.objects.create(user=user)
        self.client.force_login(user)
        response = self.client.post(reverse("account_delete"), {"password": "test-password-123"})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(User.objects.filter(pk=user.pk).exists())
        self.assertTrue(Notice.objects.filter(pk=notice.pk).exists())


class ProfileBackfillTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="backfill-user", password="test-password-123")
        self.profile = ClientProfile.objects.create(user=self.user, name="Backfill profile")
        today = timezone.now().date()
        self.notices = [
            Notice.objects.create(
                sam_notice_id=f"BF-{i}", title=f"Opportunity {i}",
                notice_type="Solicitation", posted_date=today - timedelta(days=i),
                response_deadline=timezone.now() + timedelta(days=30),
            )
            for i in range(3)
        ]
        ProfileFilter.objects.create(
            profile=self.profile,
            filter_type=ProfileFilter.FilterType.INCLUDE_KEYWORD,
            value="Opportunity",
        )
        self.run = queue_profile_backfill(self.profile, days=90)

    def test_queueing_same_active_window_reuses_existing_run(self):
        duplicate = queue_profile_backfill(self.profile, days=90)
        self.assertEqual(duplicate.pk, self.run.pk)
        self.assertEqual(ProfileBackfillRun.objects.filter(profile=self.profile, posted_from=self.run.posted_from, posted_to=self.run.posted_to).count(), 1)

    def test_pending_worker_supersedes_existing_duplicate_runs(self):
        duplicate = ProfileBackfillRun.objects.create(profile=self.profile, posted_from=self.run.posted_from, posted_to=self.run.posted_to)
        from core.backfill import process_pending_backfills
        process_pending_backfills(limit=1)
        duplicate.refresh_from_db()
        self.assertEqual(duplicate.status, ProfileBackfillRun.Status.SUPERSEDED)
        self.assertIn("Superseded", duplicate.error_detail)

    def test_backfill_resumes_across_batches_without_duplicates(self):
        first = run_profile_backfill(self.run, batch_size=1)
        self.assertEqual(first.status, ProfileBackfillRun.Status.PARTIAL)
        first.refresh_from_db()
        second = run_profile_backfill(first, batch_size=1)
        self.assertEqual(second.status, ProfileBackfillRun.Status.PARTIAL)
        second.refresh_from_db()
        third = run_profile_backfill(second, batch_size=1)
        self.assertEqual(third.status, ProfileBackfillRun.Status.SUCCEEDED)
        self.assertEqual(Match.objects.filter(profile=self.profile).count(), 3)
        self.assertEqual(third.records_evaluated, 3)

    def test_backfill_enforces_maximum_days(self):
        with self.assertRaises(ValueError):
            queue_profile_backfill(self.profile, days=91)


    def test_signed_unsubscribe_disables_future_alerts(self):
        user = User.objects.create_user(username="unsub-user", email="unsub@example.com")
        token = signing.dumps({"uid": user.pk}, salt="bidpulse.email.unsubscribe")
        response = self.client.post(reverse("unsubscribe", kwargs={"token": token}))
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertFalse(user.email_notifications_enabled)

    def test_signed_email_verification_enables_alert_eligibility(self):
        user = User.objects.create_user(username="verify-user", email="verify@example.com")
        token = signing.dumps(
            {"uid": user.pk, "email": user.email.casefold()}, salt="bidpulse.email.verify"
        )
        response = self.client.post(reverse("verify_email", kwargs={"token": token}))
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertIsNotNone(user.email_verified_at)


    def test_unverified_user_does_not_receive_opportunity_alerts(self):
        from core.alerts import queue_profile_alerts
        from core.models import Alert
        user = User.objects.create_user(username="unverified-alerts", email="pending@example.com")
        profile = ClientProfile.objects.create(user=user, name="Unverified profile")
        notice = Notice.objects.create(
            sam_notice_id="UNVERIFIED-1", title="Relevant opportunity",
            notice_type="Solicitation", posted_date=timezone.now().date(),
            response_deadline=timezone.now() + timedelta(days=10),
        )
        Match.objects.create(profile=profile, notice=notice)
        queue_profile_alerts()
        self.assertFalse(Alert.objects.filter(profile=profile).exists())

    def test_backfill_cap_counts_only_active_matches(self):
        self.notices[0].is_active = False
        self.notices[0].save(update_fields=["is_active"])
        inactive = Match.objects.create(
            profile=self.profile, notice=self.notices[0],
            status=Match.Status.WITHDRAWN,
        )
        run = queue_profile_backfill(self.profile, days=90)
        result = run_profile_backfill(run, limit=1, batch_size=3)
        self.assertEqual(result.status, ProfileBackfillRun.Status.SUCCEEDED)
        self.assertEqual(
            Match.objects.filter(profile=self.profile, status=Match.Status.ACTIVE).count(),
            1,
        )
        inactive.refresh_from_db()
        self.assertEqual(inactive.status, Match.Status.WITHDRAWN)

    def test_reactivated_matches_count_toward_the_active_cap(self):
        withdrawn = Match.objects.create(
            profile=self.profile, notice=self.notices[0],
            status=Match.Status.WITHDRAWN,
        )
        result = run_profile_backfill(self.run, limit=1, batch_size=3)
        withdrawn.refresh_from_db()
        self.assertEqual(withdrawn.status, Match.Status.ACTIVE)
        self.assertEqual(result.matches_created, 0)
        self.assertEqual(
            Match.objects.filter(profile=self.profile, status=Match.Status.ACTIVE).count(),
            1,
        )
        self.assertEqual(result.status, ProfileBackfillRun.Status.SUCCEEDED)

    def test_profile_without_positive_filter_is_not_backfilled_into_matches(self):
        self.profile.filters.all().delete()
        run = queue_profile_backfill(self.profile, days=90)
        result = run_profile_backfill(run, batch_size=10)
        self.assertEqual(result.status, ProfileBackfillRun.Status.SUCCEEDED)
        self.assertEqual(Match.objects.filter(profile=self.profile, status=Match.Status.ACTIVE).count(), 0)


    def test_failed_backfill_can_be_retried_without_mutating_the_old_run(self):
        failed = self.run
        failed.status = ProfileBackfillRun.Status.FAILED
        failed.error_detail = "Backfill failed (OperationalError)."
        failed.save(update_fields=["status", "error_detail"])
        self.client.force_login(self.user)
        response = self.client.post(reverse("profile_backfill_retry", args=[self.profile.pk]))
        self.assertRedirects(response, reverse("profile_detail", args=[self.profile.pk]))
        failed.refresh_from_db()
        self.assertEqual(failed.status, ProfileBackfillRun.Status.FAILED)
        retry = ProfileBackfillRun.objects.exclude(pk=failed.pk).get(profile=self.profile)
        self.assertEqual(retry.status, ProfileBackfillRun.Status.QUEUED)
        self.assertEqual(retry.posted_from, timezone.now().date() - timedelta(days=89))

    def test_superseded_backfill_is_not_offered_as_a_failure_retry(self):
        run = self.run
        run.status = ProfileBackfillRun.Status.FAILED
        run.error_detail = "Superseded by an earlier active backfill for the same profile and date window."
        run.save(update_fields=["status", "error_detail"])
        self.assertEqual(run.display_status, "Superseded")
        self.assertFalse(run.can_retry)
