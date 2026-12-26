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
