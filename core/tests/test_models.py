from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from core.models import ClientProfile, ProfileFilter, Subscription, User


class ProfileFilterValidationTests(SimpleTestCase):
    def test_naics_requires_six_digits(self):
        item = ProfileFilter(profile_id=1, filter_type=ProfileFilter.FilterType.NAICS, value="12345")
        with self.assertRaises(ValidationError):
            item.clean()

    def test_naics_accepts_six_digits(self):
        item = ProfileFilter(profile_id=1, filter_type=ProfileFilter.FilterType.NAICS, value="541512")
        item.clean()

    def test_clean_normalizes_filter_value_before_constraint_validation(self):
        item = ProfileFilter(
            profile_id=1, filter_type=ProfileFilter.FilterType.AGENCY, value="  DEPARTMENT   OF DEFENSE "
        )
        item.clean()
        self.assertEqual(item.normalized_value, "department of defense")
        self.assertEqual(item.value, "DEPARTMENT OF DEFENSE")

    def test_deadline_filter_requires_iso_date(self):
        item = ProfileFilter(
            profile_id=1, filter_type=ProfileFilter.FilterType.DEADLINE_FROM, value="12/22/2026"
        )
        with self.assertRaises(ValidationError):
            item.clean()

    def test_empty_filter_is_rejected(self):
        item = ProfileFilter(profile_id=1, filter_type=ProfileFilter.FilterType.AGENCY, value="  ")
        with self.assertRaises(ValidationError):
            item.clean()


class UserTimezoneValidationTests(SimpleTestCase):
    def test_valid_iana_timezone(self):
        user = User(username="tester", timezone="America/New_York")
        user.clean()

    def test_invalid_timezone_is_rejected(self):
        user = User(username="tester", timezone="Mars/Olympus")
        with self.assertRaises(ValidationError):
            user.clean()



class ProfileLimitTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="profile-limit-user")

    def test_starter_is_limited_to_three_unarchived_profiles(self):
        for index in range(3):
            ClientProfile.objects.create(user=self.user, name=f"Client {index}")
        with self.assertRaises(ValidationError):
            ClientProfile.objects.create(user=self.user, name="Client 4")

    def test_archiving_frees_a_profile_slot(self):
        profiles = [
            ClientProfile.objects.create(user=self.user, name=f"Client {index}")
            for index in range(3)
        ]
        profiles[0].archived_at = timezone.now()
        profiles[0].save(update_fields=["archived_at"])
        ClientProfile.objects.create(user=self.user, name="Replacement")

    def test_pro_plan_allows_fifteen_profiles(self):
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        for index in range(15):
            ClientProfile.objects.create(user=self.user, name=f"Client {index}")
        self.assertEqual(self.user.client_profiles.filter(archived_at__isnull=True).count(), 15)

    def test_invalid_filter_is_rejected_on_save(self):
        profile = ClientProfile.objects.create(user=self.user, name="Validation")
        with self.assertRaises(ValidationError):
            ProfileFilter.objects.create(
                profile=profile, filter_type=ProfileFilter.FilterType.NAICS, value="12345"
            )
