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
