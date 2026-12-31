import os
from unittest.mock import patch

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.alerts import queue_profile_alerts
from core.models import ClientProfile, PollingState, Subscription, User
from core.sam_csv import FEED_KEY as FILE_FEED
from core.sam_gov import FEED_KEY as API_FEED
from core.support import notify_owners_of_problems


class OwnerControlTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="boss", email="boss@example.com", password="Owner-strong-password-1!",
            is_staff=True,
        )
        self.customer = User.objects.create_user(
            username="cust", email="cust@example.com", password="Owner-strong-password-1!",
        )

    def act(self, user, **data):
        return self.client.post(reverse("owner_user_action", args=[user.pk]), data)

    def test_customers_cannot_use_owner_controls(self):
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse("owner_user", args=[self.owner.pk])).status_code, 404)
        self.assertEqual(self.act(self.customer, action="plan", plan="agency").status_code, 404)
        self.assertFalse(Subscription.objects.exists())

    def test_blocking_stops_access_and_alerts_and_protects_owners(self):
        User.objects.filter(pk=self.customer.pk).update(email_verified_at=timezone.now())
        ClientProfile.objects.create(user=self.customer, name="Client")
        self.assertEqual(queue_profile_alerts()["profiles_checked"], 1)
        other = self.client_class()
        other.force_login(self.customer)
        self.client.force_login(self.owner)
        self.act(self.customer, action="block")
        self.assertEqual(other.get(reverse("dashboard")).status_code, 302)
        self.assertEqual(queue_profile_alerts()["profiles_checked"], 0)
        self.act(self.owner, action="block")
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)

    def test_plan_change_and_verification_resend(self):
        self.client.force_login(self.owner)
        self.act(self.customer, action="plan", plan="pro")
        self.act(self.customer, action="plan", plan="agency")
        self.assertEqual(Subscription.objects.get().plan, "agency")
        with self.settings(DEFAULT_FROM_EMAIL="from@example.com"):
            with patch.dict(os.environ, {"BRASSFERN_BASE_URL": "https://example.com"}):
                self.act(self.customer, action="verify")
        self.assertEqual(mail.outbox[-1].to, ["cust@example.com"])

    def test_downgrade_below_profile_count_is_refused(self):
        Subscription.objects.create(user=self.customer, plan="pro", status="active")
        for number in range(4):
            ClientProfile.objects.create(user=self.customer, name=f"Client {number}")
        self.client.force_login(self.owner)
        self.act(self.customer, action="plan", plan="starter")
        self.assertEqual(Subscription.objects.get().plan, "pro")

    def test_health_flags_a_failing_import(self):
        self.client.force_login(self.owner)
        PollingState.objects.create(
            feed_key=FILE_FEED, last_success_at=timezone.now(), failure_count=1, last_error="boom"
        )
        page = self.client.get(reverse("owner_home"))
        feed = page.context["health"]["feeds"][1]
        self.assertFalse(feed["ok"])
        self.assertContains(page, "boom")

    def test_owner_is_not_a_customer(self):
        User.objects.filter(pk=self.owner.pk).update(email_verified_at=timezone.now())
        ClientProfile.objects.create(user=self.owner, name="Mine")
        self.assertEqual(queue_profile_alerts()["profiles_checked"], 0)
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("owner_home"))
        page = self.client.get(reverse("owner_home"))
        self.assertEqual(dict(page.context["stats"])["Customers"], 1)
        self.assertEqual(dict(page.context["stats"])["Client profiles"], 0)
        self.assertNotIn(self.owner, page.context["users"])

    def test_problems_are_emailed_to_owners_once_a_day(self):
        User.objects.filter(pk=self.owner.pk).update(email_verified_at=timezone.now())
        for key in (FILE_FEED, API_FEED):
            PollingState.objects.create(feed_key=key, last_success_at=timezone.now())
        self.assertEqual(notify_owners_of_problems(), 0)
        PollingState.objects.filter(feed_key=FILE_FEED).update(failure_count=1, last_error="boom")
        with self.settings(DEFAULT_FROM_EMAIL="from@example.com"):
            self.assertEqual(notify_owners_of_problems(), 1)
            self.assertEqual(notify_owners_of_problems(), 0)
        self.assertEqual([m.to for m in mail.outbox], [["boss@example.com"]])
