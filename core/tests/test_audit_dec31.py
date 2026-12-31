from django.test import TestCase
from django.urls import reverse

from core.forms import AccountSettingsForm, ProfileFilterForm
from core.models import ClientProfile, ProfileBackfillRun, ProfileFilter, User


class AuditFixTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="auditor", email="auditor@example.com", password="Audit-strong-password-1!",
        )
        self.profile = ClientProfile.objects.create(user=self.user, name="Client")
        self.client.force_login(self.user)

    def test_switching_a_profile_back_on_rechecks_notices(self):
        url = reverse("profile_edit", args=[self.profile.pk])
        self.client.post(url, {"name": "Client"})
        self.assertFalse(ProfileBackfillRun.objects.exists())
        self.client.post(url, {"name": "Client", "is_active": "on"})
        self.assertEqual(ProfileBackfillRun.objects.count(), 1)

    def test_dashboard_counts_filters_per_profile(self):
        for value in ("cloud", "network"):
            ProfileFilter.objects.create(profile=self.profile, filter_type="include_keyword", value=value)
        page = self.client.get(reverse("dashboard"))
        card = page.context["profiles"][0]
        self.assertEqual((card.filter_total, card.match_total), (2, 0))

    def test_account_email_cannot_be_blank_or_taken(self):
        User.objects.create_user(username="other", email="taken@example.com", password="x-Strong-pass-1!")
        for address in ("", "Taken@example.com"):
            form = AccountSettingsForm(
                {"email": address, "timezone": "Africa/Lagos"},
                instance=User.objects.get(pk=self.user.pk),
            )
            self.assertFalse(form.is_valid(), address)

    def test_second_deadline_filter_explains_what_to_do(self):
        ProfileFilter.objects.create(profile=self.profile, filter_type="deadline_from", value="2027-01-01")
        form = ProfileFilterForm(
            {"filter_type": "deadline_from", "value": "2027-02-01"}, profile=self.profile
        )
        self.assertFalse(form.is_valid())
        self.assertIn("Remove it first", str(form.errors))
