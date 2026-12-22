from django.test import SimpleTestCase

from core.matching import normalize_exact, phrase_matches


class PhraseMatchingTests(SimpleTestCase):
    def test_matches_phrase_case_insensitively(self):
        self.assertTrue(phrase_matches("IT Services and support", "it services"))

    def test_does_not_match_inside_another_word(self):
        self.assertFalse(phrase_matches("support with the team", "it"))

    def test_matches_punctuation_delimited_phrase(self):
        self.assertTrue(phrase_matches("Cloud/IT modernization", "IT"))

    def test_empty_phrase_never_matches(self):
        self.assertFalse(phrase_matches("anything", "  "))


class ExactAgencyNormalizationTests(SimpleTestCase):
    def test_normalizes_case_and_repeated_whitespace(self):
        self.assertEqual(
            normalize_exact("  DEPARTMENT   OF DEFENSE "),
            normalize_exact("Department of Defense"),
        )

    def test_does_not_allow_partial_agency_match(self):
        self.assertNotEqual(
            normalize_exact("Army"),
            normalize_exact("Army Corps of Engineers"),
        )


from django.core.exceptions import ValidationError

from core.models import ProfileFilter, User


class ProfileFilterValidationTests(SimpleTestCase):
    def test_naics_requires_six_digits(self):
        item = ProfileFilter(profile_id=1, filter_type=ProfileFilter.FilterType.NAICS, value="12345")
        with self.assertRaises(ValidationError):
            item.clean()

    def test_naics_accepts_six_digits(self):
        item = ProfileFilter(profile_id=1, filter_type=ProfileFilter.FilterType.NAICS, value="541512")
        item.clean()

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
