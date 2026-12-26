from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import RateLimitBucket


LIMITS = {
    "login": {"window_seconds": 900, "max_attempts": 2},
    "signup": {"window_seconds": 3600, "max_attempts": 1},
    "password_reset": {"window_seconds": 3600, "max_attempts": 1},
    "password_reset_confirm": {"window_seconds": 900, "max_attempts": 1},
    "verify_email": {"window_seconds": 3600, "max_attempts": 1},
    "resend_verification": {"window_seconds": 3600, "max_attempts": 1},
    "account_delete": {"window_seconds": 900, "max_attempts": 1},
}


@override_settings(BRASSFERN_RATE_LIMITS=LIMITS)
class PersistentAuthRateLimitTests(TestCase):
    def test_login_limits_are_shared_between_clients_and_persisted(self):
        first = Client()
        second = Client()
        first.post(reverse("login"), {"username": "same-user", "password": "wrong"})
        second.post(reverse("login"), {"username": "same-user", "password": "wrong"})

        blocked = first.post(
            reverse("login"), {"username": "same-user", "password": "wrong"}
        )

        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked["Retry-After"]), 0)
        buckets = RateLimitBucket.objects.all()
        self.assertEqual(buckets.count(), 2)  # one IP bucket and one identity bucket
        self.assertTrue(all(len(bucket.key_hash) == 64 for bucket in buckets))
        self.assertNotIn("same-user", " ".join(b.key_hash for b in buckets))

    def test_signup_password_reset_confirmation_verification_and_resend_are_limited(self):
        signup_url = reverse("signup")
        self.assertEqual(self.client.post(signup_url, {}).status_code, 200)
        self.assertEqual(self.client.post(signup_url, {}).status_code, 429)

        reset_url = reverse("password_reset")
        self.assertEqual(self.client.post(reset_url, {"email": "unknown@example.com"}).status_code, 302)
        self.assertEqual(self.client.post(reset_url, {"email": "unknown@example.com"}).status_code, 429)

        confirm_url = reverse(
            "password_reset_confirm", kwargs={"uidb64": "eA", "token": "invalid"}
        )
        self.client.post(confirm_url, {"new_password1": "x", "new_password2": "x"})
        self.assertEqual(
            self.client.post(
                confirm_url, {"new_password1": "x", "new_password2": "x"}
            ).status_code,
            429,
        )

        verify_url = reverse("verify_email", kwargs={"token": "invalid-token"})
        self.assertEqual(self.client.post(verify_url).status_code, 200)
        self.assertEqual(self.client.post(verify_url).status_code, 429)

        user = get_user_model().objects.create_user(
            username="resend-user", email="resend@example.com", password="Strong-password-123!"
        )
        self.client.force_login(user)
        resend_url = reverse("resend_verification")
        self.assertEqual(self.client.post(resend_url).status_code, 302)
        self.assertEqual(self.client.post(resend_url).status_code, 429)

        delete_url = reverse("account_delete")
        self.assertEqual(self.client.post(delete_url, {"password": "wrong"}).status_code, 302)
        self.assertEqual(
            self.client.post(delete_url, {"password": "wrong"}).status_code, 429
        )

    def test_blocked_ip_cannot_create_unbounded_random_token_buckets(self):
        first = reverse("verify_email", kwargs={"token": "first-random-token"})
        second = reverse("verify_email", kwargs={"token": "second-random-token"})
        self.assertEqual(self.client.post(first).status_code, 200)
        blocked = self.client.post(second)
        self.assertEqual(blocked.status_code, 429)
        # One IP bucket and only the first token bucket should exist.
        self.assertEqual(RateLimitBucket.objects.count(), 2)

    def test_fixed_window_expires_and_allows_new_attempts(self):
        url = reverse("signup")
        self.client.post(url, {})
        blocked = self.client.post(url, {})
        self.assertEqual(blocked.status_code, 429)

        bucket = RateLimitBucket.objects.get()
        bucket.window_started_at = timezone.now() - timedelta(hours=2)
        bucket.save(update_fields=["window_started_at"])
        allowed = self.client.post(url, {})
        self.assertEqual(allowed.status_code, 200)

    def test_get_requests_do_not_consume_authentication_attempts(self):
        url = reverse("login")
        self.client.get(url)
        self.client.get(url)
        self.client.post(url, {"username": "x", "password": "bad"})
        self.assertEqual(RateLimitBucket.objects.count(), 2)
