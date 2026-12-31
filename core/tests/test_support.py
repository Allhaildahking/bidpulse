from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Feedback, User


class SupportTests(TestCase):
    def make(self, name):
        return User.objects.create_user(
            username=name, email=f"{name}@example.com",
            password="Support-strong-password-1!", email_verified_at=timezone.now(),
        )

    def setUp(self):
        self.owner, self.customer = self.make("boss"), self.make("customer")
        call_command("make_owner", "boss", stdout=open("/dev/null", "w"))
        self.owner.refresh_from_db()

    def test_only_the_owner_sees_the_owner_page_or_replies(self):
        item = Feedback.objects.create(user=self.customer, message="Help")
        self.client.force_login(self.customer)
        self.assertEqual(self.client.get(reverse("owner_home")).status_code, 404)
        reply = reverse("owner_reply", args=[item.pk])
        self.assertEqual(self.client.post(reply, {"reply": "hi"}).status_code, 404)
        item.refresh_from_db()
        self.assertEqual(item.reply, "")

    def test_message_and_reply_round_trip(self):
        self.client.force_login(self.customer)
        self.client.post(reverse("feedback"), {"kind": "complaint", "message": "Broken link"})
        item = Feedback.objects.get()
        self.assertEqual(mail.outbox[-1].to, ["boss@example.com"])

        self.client.force_login(self.owner)
        page = self.client.get(reverse("owner_home"))
        self.assertContains(page, "Broken link")
        self.assertEqual(dict(page.context["stats"])["Customers"], 1)
        self.client.post(reverse("owner_reply", args=[item.pk]), {"reply": "Fixed now"})
        self.assertEqual(mail.outbox[-1].to, ["customer@example.com"])

        self.client.force_login(self.customer)
        self.assertContains(self.client.get(reverse("feedback")), "Fixed now")

    def test_messages_are_private_to_their_sender(self):
        Feedback.objects.create(user=self.owner, message="Private note")
        self.client.force_login(self.customer)
        self.assertNotContains(self.client.get(reverse("feedback")), "Private note")
