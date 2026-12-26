from datetime import timedelta
from unittest.mock import patch

from django.core import signing
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import User


class EmailVerificationSecurityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="customer",
            email="customer@example.com",
            password="Strong-password-123!",
        )
        self.token = signing.dumps(
            {"uid": self.user.pk, "email": self.user.email.casefold()},
            salt="bidpulse.email.verify",
        )
        self.url = reverse("verify_email", kwargs={"token": self.token})

    def test_get_displays_confirmation_without_verifying_address(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Confirm email address")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email_verified_at)

    def test_post_confirms_address(self):
        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You're verified")
        self.user.refresh_from_db()
        self.assertIsNotNone(self.user.email_verified_at)

    def test_confirmation_requires_csrf_token(self):
        browser = Client(enforce_csrf_checks=True)
        response = browser.get(self.url)
        self.assertEqual(response.status_code, 200)
        rejected = browser.post(self.url)
        self.assertEqual(rejected.status_code, 403)
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email_verified_at)

    def test_token_is_invalid_after_email_address_changes(self):
        self.user.email = "new-address@example.com"
        self.user.save(update_fields=["email"])

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Link invalid or expired")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email_verified_at)

    def test_expired_token_cannot_verify_address(self):
        old_timestamp = timezone.now().timestamp() - timedelta(hours=25).total_seconds()
        with patch("django.core.signing.time.time", return_value=old_timestamp):
            expired_token = signing.dumps(
                {"uid": self.user.pk, "email": self.user.email.casefold()},
                salt="bidpulse.email.verify",
            )

        response = self.client.post(
            reverse("verify_email", kwargs={"token": expired_token})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Link invalid or expired")
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email_verified_at)
