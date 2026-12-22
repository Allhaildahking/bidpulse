from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from core.models import ProfileFilter, User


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
