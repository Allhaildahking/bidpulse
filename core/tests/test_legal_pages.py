from django.test import TestCase, override_settings
from django.urls import reverse


class LegalPageTests(TestCase):
    @override_settings(BRASSFERN_CONTACT_EMAIL="")
    def test_pages_are_public_and_linked_from_signup(self):
        for name in ("privacy", "terms"):
            self.assertContains(self.client.get(reverse(name)), "Help page")
            self.assertContains(self.client.get(reverse("signup")), reverse(name))

    @override_settings(BRASSFERN_CONTACT_EMAIL="hello@example.com")
    def test_contact_email_is_shown_when_set(self):
        self.assertContains(self.client.get(reverse("privacy")), "mailto:hello@example.com")

    def test_default_contact_address(self):
        self.assertContains(self.client.get(reverse("terms")), "mailto:brassfern.team@gmail.com")
