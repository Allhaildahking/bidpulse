from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.alerts import _email_content
from core.models import Alert, AlertItem, ClientProfile, Match, Notice, User
from core.opportunities import group_listings


class GroupingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="g", password="Group-strong-password-1!")
        self.profile = ClientProfile.objects.create(user=self.user, name="Client")

    def add(self, key, number, title, posted_days, deadline_days):
        now = timezone.now()
        notice = Notice.objects.create(
            sam_notice_id=key, solicitation_number=number, title=title,
            notice_type="Solicitation", ui_link=f"https://sam.gov/opp/{key}",
            posted_date=now.date() - timedelta(days=posted_days),
            response_deadline=now + timedelta(days=deadline_days),
        )
        return Match.objects.create(profile=self.profile, notice=notice, status=Match.Status.ACTIVE)

    def test_repeats_show_once_and_keep_every_notice(self):
        old = self.add("OLD", "95-1", "Operations and Maintenance", 9, 10)
        new = self.add("NEW", "95-1", "Operations and  maintenance", 1, 24)
        other_title = self.add("B", "95-1", "Different work", 1, 5)
        no_number = [self.add(k, "", "Same title", 1, 5) for k in ("C", "D")]
        listings = group_listings(Match.objects.select_related("notice").order_by("pk"))
        self.assertEqual(listings, [new, other_title, *no_number])
        self.assertEqual(listings[0].others, [old])

        # The older notice closes sooner, so the whole listing counts as urgent.
        Notice.objects.filter(pk=old.notice.pk).update(
            response_deadline=timezone.now() + timedelta(days=2)
        )
        self.client.force_login(self.user)
        home = self.client.get(reverse("dashboard"))
        lead = next(m for m in home.context["closing_soon"] if m.pk == new.pk)
        self.assertEqual(lead.soonest, old.notice)
        self.assertContains(home, "Another notice closes sooner")
        page = self.client.get(reverse("profile_detail", args=[self.profile.pk]))
        self.assertEqual(page.context["notice_count"], 4)
        self.assertContains(page, "https://sam.gov/opp/OLD")

        alert = Alert.objects.create(
            profile=self.profile, kind=Alert.Kind.DIGEST, recipient_email="a@example.com",
            idempotency_key="g1", scheduled_for=timezone.now(),
        )
        for match in Match.objects.all():
            AlertItem.objects.create(alert=alert, match=match)
        _, html_body, text_body = _email_content(alert)
        self.assertEqual(html_body.count('data-listing="1"'), 4)
        urgent = html_body.split("Later deadlines")[0]
        self.assertIn("opp/NEW", urgent)
        self.assertIn("Another notice closes sooner", urgent)
        for link in ("opp/OLD", "opp/NEW"):
            self.assertIn(link, html_body)
            self.assertIn(link, text_body)
