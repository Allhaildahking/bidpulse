from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from core.middleware import _client_ip


class AuditFixTests(TestCase):
    @override_settings(BRASSFERN_TRUST_X_FORWARDED_FOR=True)
    def test_visitors_behind_the_same_proxy_are_told_apart(self):
        factory = RequestFactory()
        seen = {
            _client_ip(factory.get(
                "/", HTTP_CF_CONNECTING_IP=visitor, HTTP_X_FORWARDED_FOR=f"{visitor}, 10.0.0.1"
            ))
            for visitor in ("203.0.113.5", "203.0.113.6")
        }
        self.assertEqual(seen, {"203.0.113.5", "203.0.113.6"})

    @override_settings(BRASSFERN_TRUST_X_FORWARDED_FOR=False)
    def test_header_is_ignored_without_a_trusted_proxy(self):
        request = RequestFactory().get("/", HTTP_CF_CONNECTING_IP="203.0.113.5")
        self.assertEqual(_client_ip(request), "127.0.0.1")

    def test_admin_password_guessing_is_limited(self):
        data = {"username": "admin", "password": "wrong"}
        statuses = [self.client.post("/admin/login/", data).status_code for _ in range(9)]
        self.assertNotIn(429, statuses[:8])
        self.assertEqual(statuses[8], 429)

    def test_signup_detects_timezone_only_on_a_fresh_form(self):
        self.assertContains(self.client.get(reverse("signup")), "timezone.js")
        self.assertNotContains(self.client.post(reverse("signup"), {"username": "x"}), "timezone.js")
