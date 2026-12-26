import re

from django.conf import settings
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import ClientProfile, User


@override_settings(
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    DEFAULT_FROM_EMAIL="Brassfern <test@example.com>",
)
class PasswordRecoveryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="recover-me",
            email="recover@example.com",
            password="Original-strong-password-123!",
        )

    def test_password_reset_email_and_token_complete_end_to_end(self):
        response = self.client.post(
            reverse("password_reset"), {"email": self.user.email}
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])

        match = re.search(
            r"/accounts/reset/([^/]+)/([^/]+)/", mail.outbox[0].body
        )
        self.assertIsNotNone(match, "Reset email must contain a usable reset URL.")
        uidb64, token = match.groups()
        confirm_url = reverse(
            "password_reset_confirm", kwargs={"uidb64": uidb64, "token": token}
        )

        response = self.client.get(confirm_url, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose a new password")
        confirm_path = response.request["PATH_INFO"]
        response = self.client.post(
            confirm_path,
            {
                "new_password1": "Replacement-strong-password-456!",
                "new_password2": "Replacement-strong-password-456!",
            },
        )
        self.assertRedirects(response, reverse("password_reset_complete"))
        self.user.refresh_from_db()
        self.assertTrue(
            self.user.check_password("Replacement-strong-password-456!")
        )
        self.assertFalse(self.user.check_password("Original-strong-password-123!"))

    def test_unknown_email_has_same_success_response_and_sends_nothing(self):
        response = self.client.post(
            reverse("password_reset"), {"email": "nobody@example.com"}
        )
        self.assertRedirects(response, reverse("password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def test_password_reset_link_is_invalid_after_successful_use(self):
        self.client.post(reverse("password_reset"), {"email": self.user.email})
        match = re.search(r"/accounts/reset/([^/]+)/([^/]+)/", mail.outbox[0].body)
        uidb64, token = match.groups()
        confirm_url = reverse(
            "password_reset_confirm", kwargs={"uidb64": uidb64, "token": token}
        )
        response = self.client.get(confirm_url, follow=True)
        confirm_path = response.request["PATH_INFO"]
        self.client.post(
            confirm_path,
            {
                "new_password1": "Replacement-strong-password-456!",
                "new_password2": "Replacement-strong-password-456!",
            },
        )
        response = self.client_class().get(confirm_url, follow=True)
        self.assertContains(response, "invalid or expired")

    def test_password_reset_invalidates_other_authenticated_sessions(self):
        second_client = self.client_class()
        self.assertTrue(
            self.client.login(
                username="recover-me", password="Original-strong-password-123!"
            )
        )
        self.assertTrue(
            second_client.login(
                username="recover-me", password="Original-strong-password-123!"
            )
        )
        self.client.post(reverse("password_reset"), {"email": self.user.email})
        match = re.search(r"/accounts/reset/([^/]+)/([^/]+)/", mail.outbox[0].body)
        uidb64, token = match.groups()
        confirm_url = reverse(
            "password_reset_confirm", kwargs={"uidb64": uidb64, "token": token}
        )
        response = self.client.get(confirm_url, follow=True)
        confirm_path = response.request["PATH_INFO"]
        self.client.post(
            confirm_path,
            {
                "new_password1": "Replacement-strong-password-456!",
                "new_password2": "Replacement-strong-password-456!",
            },
        )
        response = second_client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response.url)


class AccountIsolationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username="tenant-one", password="Tenant-one-password-123!"
        )
        self.other = User.objects.create_user(
            username="tenant-two", password="Tenant-two-password-123!"
        )
        self.private_profile = ClientProfile.objects.create(
            user=self.owner, name="Confidential client"
        )

    def test_other_user_cannot_read_edit_or_archive_profile(self):
        self.client.force_login(self.other)
        detail = self.client.get(
            reverse("profile_detail", args=[self.private_profile.pk])
        )
        edit = self.client.get(
            reverse("profile_edit", args=[self.private_profile.pk])
        )
        archive = self.client.post(
            reverse("profile_archive", args=[self.private_profile.pk])
        )
        self.assertEqual(detail.status_code, 404)
        self.assertEqual(edit.status_code, 404)
        self.assertEqual(archive.status_code, 404)
        self.private_profile.refresh_from_db()
        self.assertIsNone(self.private_profile.archived_at)

    def test_user_dashboard_does_not_expose_another_tenant_profile(self):
        self.client.force_login(self.other)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Confidential client")

    def test_unauthenticated_user_cannot_access_account_settings_or_delete(self):
        settings_response = self.client.get(reverse("account_settings"))
        delete_response = self.client.post(reverse("account_delete"), {"password": "x"})
        self.assertEqual(settings_response.status_code, 302)
        self.assertEqual(delete_response.status_code, 302)


class SessionSecurityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="session-user", password="Session-password-123!"
        )

    def test_login_rotates_session_key(self):
        self.client.get(reverse("login"))
        before = self.client.session.session_key
        self.assertTrue(
            self.client.login(
                username="session-user", password="Session-password-123!"
            )
        )
        after = self.client.session.session_key
        self.assertNotEqual(before, after)

    def test_logout_is_post_only_and_ends_session(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("logout"))
        self.assertEqual(response.status_code, 405)
        response = self.client.post(reverse("logout"))
        self.assertEqual(response.status_code, 302)
        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.status_code, 302)

    def test_secure_cookie_flags_follow_debug_mode(self):
        self.assertEqual(settings.SESSION_COOKIE_SECURE, not settings.DEBUG)
        self.assertEqual(settings.CSRF_COOKIE_SECURE, not settings.DEBUG)
