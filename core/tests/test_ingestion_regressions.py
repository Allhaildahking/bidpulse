from datetime import date
from unittest.mock import patch

from django.core.management.base import CommandError
from django.test import TestCase

from core.management.commands.bidpulse_cycle import Command
from core.models import ClientProfile, ProfileFilter, User
from core.forms import ProfileFilterForm
from core.sam_gov import SamGovError


class IngestionCycleFailureTests(TestCase):
    def test_backfills_and_alerts_run_even_when_ingestion_fails(self):
        with patch("core.management.commands.bidpulse_cycle.ingest_opportunities",
                   side_effect=SamGovError("SAM.gov rate limit reached.")), \
             patch("core.management.commands.bidpulse_cycle.process_pending_backfills",
                   return_value={"processed": 0, "partial": 0, "succeeded": 0, "failed": 0}) as backfills, \
             patch("core.management.commands.bidpulse_cycle.process_alerts",
                   return_value={
                       "queued": {"alerts_created": 0, "items_added": 0},
                       "delivery": {"sent": 0, "failed": 0, "skipped": 0},
                   }) as alerts:
            with self.assertRaisesRegex(CommandError, "SAM.gov ingestion failed"):
                Command().handle(
                    force_poll=True, posted_days=2, max_pages=1, page_size=10,
                    max_seconds=30, skip_backfills=False, skip_alerts=False,
                    alert_limit=10,
                )
        backfills.assert_called_once_with(limit=2)
        alerts.assert_called_once_with(limit=10)


class ImpossibleDeadlineValidationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="deadline-check", email="deadline@example.com", password="test-password-123"
        )
        self.profile = ClientProfile.objects.create(user=self.user, name="Deadline profile")

    def test_impossible_deadline_filter_is_a_form_error(self):
        form = ProfileFilterForm(
            {"filter_type": ProfileFilter.FilterType.DEADLINE_FROM, "value": "2026-02-30"},
            profile=self.profile,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("value", form.errors)

    def test_profile_page_renders_form_error_for_impossible_deadline(self):
        self.client.force_login(self.user)
        from django.urls import reverse
        response = self.client.post(
            reverse("profile_detail", args=[self.profile.pk]),
            {
                "action": "add_filter",
                "filter_type": ProfileFilter.FilterType.DEADLINE_FROM,
                "value": "2026-02-30",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "real date")
        self.assertFalse(self.profile.filters.exists())
