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


class NoticeListingTests(DashboardScopeTests):
    def test_dashboard_keeps_distinct_notice_ids_for_same_solicitation(self):
        newer = Notice.objects.create(
            sam_notice_id="DASHBOARD-2", title="IT modernization services amendment",
            notice_type="Solicitation", solicitation_number="DASH-SOL-1",
            agency_name="DEPT OF DEFENSE.ARMY",
            posted_date=timezone.now().date() + timedelta(days=1),
        )
        Match.objects.create(profile=self.profile, notice=newer, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["matched_notice_count"], 2)
        self.assertEqual(response.context["active_match_count"], 2)
        self.assertEqual(len(response.context["active_matches"]), 2)
        self.assertIn(newer, [match.notice for match in response.context["active_matches"]])

    def test_profile_detail_keeps_distinct_notice_ids_and_history(self):
        newer = Notice.objects.create(
            sam_notice_id="DASHBOARD-3", title="IT modernization services amendment",
            notice_type="Solicitation", solicitation_number="DASH-SOL-1",
            agency_name="DEPT OF DEFENSE.ARMY",
            posted_date=timezone.now().date() + timezone.timedelta(days=1),
        )
        Match.objects.create(profile=self.profile, notice=newer, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("profile_detail", args=[self.profile.pk]))
        self.assertEqual(response.context["matched_notice_count"], 2)
        self.assertEqual(len(response.context["matches"]), 2)
        self.assertIn(newer, [match.notice for match in response.context["matches"]])
        self.assertEqual(Match.objects.filter(profile=self.profile).count(), 2)

    def test_deadline_display_keeps_source_offset_and_never_assumes_utc(self):
        self.notice.deadline_text = "2027-01-07T13:00:00-07:00"
        self.assertEqual(self.notice.deadline_display, "Jan 07, 2027 · 1:00 PM (UTC−07:00)")
        self.notice.deadline_text = "2027-01-07T13:00:00"
        self.assertEqual(self.notice.deadline_display, "Jan 07, 2027 · 1:00 PM (timezone not stated)")
        self.notice.deadline_text = "2027-01-07"
        self.assertEqual(self.notice.deadline_display, "Jan 07, 2027")


class NoticeQueryRegressionTests(DashboardScopeTests):
    def test_same_solicitation_under_different_agencies_stays_separate(self):
        other_agency = Notice.objects.create(
            sam_notice_id="DASHBOARD-OTHER-AGENCY",
            title="Separate agency procurement",
            notice_type="Solicitation",
            solicitation_number="DASH-SOL-1",
            agency_name="DEPARTMENT OF ENERGY",
            posted_date=self.notice.posted_date,
        )
        Match.objects.create(profile=self.profile, notice=other_agency, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["active_match_count"], 2)

    def test_same_agency_and_solicitation_do_not_merge_distinct_notice_ids(self):
        newer_id = Notice.objects.create(
            sam_notice_id="ZZZ-LATER-LOOKING",
            title="Stable tie-breaker candidate",
            notice_type="Solicitation",
            solicitation_number="DASH-SOL-1",
            agency_name="DEPT OF DEFENSE.ARMY",
            posted_date=self.notice.posted_date,
        )
        older_id = Notice.objects.create(
            sam_notice_id="AAA-STABLE",
            title="Stable tie-breaker winner",
            notice_type="Solicitation",
            solicitation_number="DASH-SOL-1",
            agency_name="DEPT OF DEFENSE.ARMY",
            posted_date=self.notice.posted_date,
        )
        Match.objects.create(profile=self.profile, notice=newer_id, status=Match.Status.ACTIVE)
        Match.objects.create(profile=self.profile, notice=older_id, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("dashboard"))
        selected = [m for m in response.context["active_matches"] if m.notice.solicitation_number == "DASH-SOL-1"]
        self.assertEqual(len(selected), 3)
        self.assertEqual(
            {m.notice.sam_notice_id for m in selected},
            {"DASHBOARD-1", "ZZZ-LATER-LOOKING", "AAA-STABLE"},
        )

    def test_profile_notice_count_is_independent_of_display_limit(self):
        for index in range(105):
            notice = Notice.objects.create(
                sam_notice_id=f"MANY-{index:03d}",
                title=f"Opportunity {index}",
                notice_type="Solicitation",
                solicitation_number=f"UNIQUE-{index:03d}",
                agency_name="DEPT OF DEFENSE",
                posted_date=self.notice.posted_date,
            )
            Match.objects.create(profile=self.profile, notice=notice, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("profile_detail", args=[self.profile.pk]))
        self.assertEqual(len(response.context["matches"]), 100)
        self.assertEqual(response.context["notice_count"], 106)
        self.assertContains(response, "Currently matching this profile")
        self.assertNotContains(response, "106 notices grouped into opportunities")

    def test_legacy_deadline_is_labelled_as_normalized_not_source_time(self):
        self.notice.deadline_text = ""
        self.notice.response_deadline = timezone.now()
        self.assertIn("UTC-normalized", self.notice.deadline_display)
        self.assertIn("original source timezone unavailable", self.notice.deadline_display)

    def test_agency_and_solicitation_text_variants_do_not_merge_notice_ids(self):
        variant = Notice.objects.create(
            sam_notice_id="DASHBOARD-CASE-VARIANT",
            title="Case variant",
            notice_type="Solicitation",
            solicitation_number=" dash-sol-1 ",
            agency_name="dept of defense.army",
            posted_date=self.notice.posted_date,
        )
        Match.objects.create(profile=self.profile, notice=variant, status=Match.Status.ACTIVE)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.context["active_match_count"], 2)


class ClosingSoonTests(DashboardScopeTests):
    def add(self, key, delta):
        notice = Notice.objects.create(
            sam_notice_id=key, title=key, notice_type="Solicitation",
            response_deadline=timezone.now() + delta,
        )
        Match.objects.create(profile=self.profile, notice=notice, status=Match.Status.ACTIVE)
        return notice

    def test_closing_soon_lists_open_deadlines_nearest_first(self):
        later = self.add("LATER", timedelta(days=30, hours=1))
        soon = self.add("SOON", timedelta(days=2, hours=1))
        closed = self.add("CLOSED", -timedelta(days=1))
        response = self.client.get(reverse("dashboard"))
        self.assertEqual([m.notice for m in response.context["closing_soon"]], [soon, later])
        self.assertEqual(soon.time_left, {"state": "urgent", "figure": "2", "label": "days left"})
        self.assertEqual(later.time_left["state"], "open")
        self.assertEqual(closed.time_left["state"], "closed")
        self.assertEqual(self.notice.time_left["state"], "none")
