from django.test import TestCase
from django.utils import timezone

from core.models import ClientProfile, User


class DeadlineFilterPageTests(TestCase):
    def setUp(self):
        user = User.objects.create_user(
            username="dates", email="dates@example.com", password="test-pass-123",
            email_verified_at=timezone.now(),
        )
        self.profile = ClientProfile.objects.create(user=user, name="Dates")
        self.client.force_login(user)
        self.url = f"/profiles/{self.profile.pk}/"

    def add(self, filter_type, value):
        return self.client.post(
            self.url, {"action": "add_filter", "filter_type": filter_type, "value": value}
        )

    def test_valid_dates_are_saved(self):
        self.assertEqual(self.add("deadline_from", "2027-01-01").status_code, 302)
        self.assertEqual(self.add("deadline_to", "2027-03-01").status_code, 302)
        self.assertEqual(self.profile.filters.count(), 2)

    def test_end_before_start_shows_a_message(self):
        self.add("deadline_from", "2027-03-01")
        response = self.add("deadline_to", "2027-01-01")
        self.assertContains(response, "Deadline start must not be after deadline end.")
        self.assertEqual(self.profile.filters.count(), 1)

    def test_second_bound_of_the_same_kind_shows_a_message(self):
        self.add("deadline_from", "2027-01-01")
        response = self.add("deadline_from", "2027-02-01")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.profile.filters.count(), 1)
