from django.conf import settings
from django.core import signing
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from core.models import ClientProfile, User


class UnsubscribeCsrfTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="unsubscribe-user",
            email="unsubscribe@example.com",
            password="Unsubscribe-strong-password-123!",
        )
        self.token = signing.dumps(
            {"uid": self.user.pk},
            salt="bidpulse.email.unsubscribe",
        )
        self.url = reverse("unsubscribe", kwargs={"token": self.token})

    def test_get_is_confirmation_only(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_notifications_enabled)

    def test_post_requires_csrf_token(self):
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.get(self.url).status_code, 200)
        response = browser.post(self.url)
        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_notifications_enabled)


class OneClickUnsubscribeTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="one-click-user",
            email="one-click@example.com",
            password="One-click-strong-password-123!",
        )
        self.token = signing.dumps(
            {"uid": self.user.pk},
            salt="bidpulse.email.unsubscribe",
        )
        self.url = reverse("unsubscribe_one_click", kwargs={"token": self.token})

    def test_rfc8058_post_unsubscribes_without_browser_csrf(self):
        browser = Client(enforce_csrf_checks=True)
        response = browser.post(
            self.url,
            data={"List-Unsubscribe": "One-Click"},
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(response.status_code, 204)
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_notifications_enabled)

    def test_one_click_endpoint_rejects_wrong_body(self):
        browser = Client(enforce_csrf_checks=True)
        response = browser.post(
            self.url,
            data={"confirm": "yes"},
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_notifications_enabled)

    def test_one_click_endpoint_rejects_invalid_token(self):
        browser = Client(enforce_csrf_checks=True)
        response = browser.post(
            reverse("unsubscribe_one_click", kwargs={"token": "invalid"}),
            data={"List-Unsubscribe": "One-Click"},
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_notifications_enabled)

    def test_one_click_endpoint_is_post_only(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 405)
        self.user.refresh_from_db()
        self.assertTrue(self.user.email_notifications_enabled)


class SecurityHardeningTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="security-user",
            email="security@example.com",
            password="Security-strong-password-123!",
        )
        self.profile = ClientProfile.objects.create(
            user=self.user,
            name="Security test profile",
        )

    def test_account_deletion_is_post_only(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("account_delete"))
        self.assertEqual(response.status_code, 405)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    @override_settings(
        BRASSFERN_RATE_LIMITS={
            "profile_create": {"window_seconds": 3600, "max_attempts": 1},
            "profile_filter": {"window_seconds": 3600, "max_attempts": 1},
        }
    )
    def test_expensive_profile_mutations_are_rate_limited_per_account(self):
        self.client.force_login(self.user)
        create_url = reverse("profile_create")
        first_create = self.client.post(create_url, {"name": "Second profile"})
        blocked_create = self.client.post(create_url, {"name": "Third profile"})
        self.assertEqual(first_create.status_code, 302)
        self.assertEqual(blocked_create.status_code, 429)

        detail_url = reverse("profile_detail", args=[self.profile.pk])
        first_filter = self.client.post(
            detail_url,
            {"action": "add_filter", "filter_type": "include_keyword", "value": "cybersecurity"},
        )
        blocked_filter = self.client.post(
            detail_url,
            {"action": "add_filter", "filter_type": "include_keyword", "value": "networking"},
        )
        self.assertEqual(first_filter.status_code, 302)
        self.assertEqual(blocked_filter.status_code, 429)

    @override_settings(DEBUG=False)
    def test_public_responses_include_restrictive_security_headers(self):
        response = self.client.get(reverse("healthz"))
        self.assertIn("default-src 'self'", response["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", response["Content-Security-Policy"])
        self.assertEqual(
            response["Permissions-Policy"],
            "camera=(), microphone=(), geolocation=()",
        )

    def test_django_password_hasher_is_not_plaintext_or_legacy_md5(self):
        self.assertNotEqual(self.user.password, "Security-strong-password-123!")
        self.assertTrue(
            self.user.password.startswith("pbkdf2_sha256$")
            or self.user.password.startswith("argon2$")
            or self.user.password.startswith("bcrypt")
        )


class SessionPolicyTests(TestCase):
    def test_sessions_have_finite_idle_and_browser_lifetime(self):
        self.assertEqual(settings.SESSION_COOKIE_AGE, 12 * 60 * 60)
        self.assertTrue(settings.SESSION_SAVE_EVERY_REQUEST)
        self.assertTrue(settings.SESSION_EXPIRE_AT_BROWSER_CLOSE)
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertEqual(settings.SESSION_COOKIE_SAMESITE, "Lax")
