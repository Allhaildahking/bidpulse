from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Alert, AlertItem, ClientProfile, Match, Notice, User


class DashboardScopeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="dashboard-user",
            email="dashboard@example.com",
            password="Dashboard-strong-password-123!",
        )
        self.profile = ClientProfile.objects.create(
            user=self.user,
            name="Federal IT",
        )
        self.notice = Notice.objects.create(
            sam_notice_id="DASHBOARD-1",
            title="IT modernization services",
            notice_type="Solicitation",
            solicitation_number="DASH-SOL-1",
            agency_name="DEPT OF DEFENSE.ARMY",
            posted_date=timezone.now().date(),
            ui_link="https://sam.gov/opp/dashboard-example/view",
        )
        self.match = Match.objects.create(
            profile=self.profile,
            notice=self.notice,
            status=Match.Status.ACTIVE,
        )
        self.alert = Alert.objects.create(
            profile=self.profile,
            kind=Alert.Kind.URGENT,
            idempotency_key="dashboard-alert-1",
            recipient_email=self.user.email,
        )
        AlertItem.objects.create(alert=self.alert, match=self.match)
        self.client.force_login(self.user)

    def test_paused_profile_is_not_counted_as_active_or_alertable(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_match_count"], 1)
        self.assertEqual(response.context["pending_alerts"], 1)

        self.profile.is_active = False
        self.profile.save(update_fields=["is_active", "updated_at"])

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["active_match_count"], 0)
        self.assertEqual(list(response.context["active_matches"]), [])
        self.assertEqual(response.context["pending_alerts"], 0)
        self.assertIn(self.profile, response.context["profiles"])

    def test_archived_profile_is_hidden_from_active_dashboard(self):
        self.profile.is_active = False
        self.profile.archived_at = timezone.now()
        self.profile.save(update_fields=["is_active", "archived_at", "updated_at"])

        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["active_match_count"], 0)
        self.assertEqual(response.context["pending_alerts"], 0)
        self.assertNotIn(self.profile, response.context["profiles"])


class OpportunityDeduplicationTests(DashboardScopeTests):
    def test_dashboard_shows_newest_notice_for_same_solicitation(self):
        newer = Notice.objects.create(
            sam_notice_id="DASHBOARD-2", title="IT modernization services amendment",
            notice_type="Solicitation", solicitation_number="DASH-SOL-1",
            agency_name="DEPT OF DEFENSE.ARMY",
            posted_date=timezone.now().date() + timedelta(days=1),
        )
        Match.objects.create(profile=self.profile, notice=newer, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["matched_notice_count"], 2)
        self.assertEqual(response.context["active_match_count"], 1)
        self.assertEqual(len(response.context["active_matches"]), 1)
        self.assertEqual(response.context["active_matches"][0].notice, newer)

    def test_profile_detail_deduplicates_display_without_deleting_matches(self):
        newer = Notice.objects.create(
            sam_notice_id="DASHBOARD-3", title="IT modernization services amendment",
            notice_type="Solicitation", solicitation_number="DASH-SOL-1",
            agency_name="DEPT OF DEFENSE.ARMY",
            posted_date=timezone.now().date() + timezone.timedelta(days=1),
        )
        Match.objects.create(profile=self.profile, notice=newer, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("profile_detail", args=[self.profile.pk]))
        self.assertEqual(response.context["matched_notice_count"], 2)
        self.assertEqual(len(response.context["matches"]), 1)
        self.assertEqual(response.context["matches"][0].notice, newer)
        self.assertEqual(Match.objects.filter(profile=self.profile).count(), 2)

    def test_deadline_display_keeps_source_offset_and_never_assumes_utc(self):
        self.notice.deadline_text = "2027-01-07T13:00:00-07:00"
        self.assertEqual(self.notice.deadline_display, "Jan 07, 2027 · 1:00 PM (UTC−07:00)")
        self.notice.deadline_text = "2027-01-07T13:00:00"
        self.assertEqual(self.notice.deadline_display, "Jan 07, 2027 · 1:00 PM (timezone not stated)")
        self.notice.deadline_text = "2027-01-07"
        self.assertEqual(self.notice.deadline_display, "Jan 07, 2027")
