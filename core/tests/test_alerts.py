import json
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from core.alerts import _email_content, deliver_pending_alerts, queue_profile_alerts, send_resend_email, send_sendliberty_email
from core.matching import evaluate_and_sync_match
from core.models import Alert, AlertItem, ClientProfile, Match, Notice, ProfileFilter, Subscription, User


class AlertPipelineTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="alerts-user", email="owner@example.com", password="test-pass-123",
            timezone="America/New_York", email_verified_at=timezone.now(),
        )
        self.profile = ClientProfile.objects.create(user=self.user, name="Federal IT")
        ProfileFilter.objects.create(
            profile=self.profile,
            filter_type=ProfileFilter.FilterType.INCLUDE_KEYWORD,
            value="IT",
        )
        self.notice = Notice.objects.create(
            sam_notice_id="ALERT-1", title="IT modernization services",
            agency_name="Department of Defense", notice_type="Solicitation",
            ui_link="https://sam.gov/opp/example/view",
        )
        self.now = datetime(2026, 12, 23, 15, 0, tzinfo=dt_timezone.utc)
        self.match = Match.objects.create(
            profile=self.profile, notice=self.notice, status=Match.Status.ACTIVE,
            matched_at=self.now, last_evaluated_at=self.now,
        )

    def test_starter_gets_one_daily_digest_with_idempotent_items(self):
        first = queue_profile_alerts(now=self.now)
        second = queue_profile_alerts(now=self.now)
        self.assertEqual(first["alerts_created"], 1)
        self.assertEqual(second["alerts_created"], 0)
        alert = Alert.objects.get()
        self.assertEqual(alert.kind, Alert.Kind.DIGEST)
        self.assertEqual(alert.idempotency_key, f"digest:{self.profile.id}:2026-12-23")
        self.assertEqual(alert.items.count(), 1)

    def test_pro_gets_urgent_alert_within_48_hours(self):
        self.notice.response_deadline = self.now + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        queue_profile_alerts(now=self.now)
        alert = Alert.objects.get()
        self.assertEqual(alert.kind, Alert.Kind.URGENT)
        self.assertEqual(alert.idempotency_key, f"urgent:{self.profile.id}:{self.match.id}:{self.match.matched_at.isoformat()}")

    def test_starter_digest_catches_matches_created_after_the_previous_digest(self):
        queue_profile_alerts(now=self.now)
        first = Alert.objects.get()
        first.status = Alert.Status.SENT
        first.sent_at = self.now
        first.save(update_fields=["status", "sent_at", "updated_at"])

        later_notice = Notice.objects.create(
            sam_notice_id="ALERT-2",
            title="Network security services",
            notice_type="Solicitation",
            ui_link="https://sam.gov/opp/example-2/view",
        )
        later_match = Match.objects.create(
            profile=self.profile,
            notice=later_notice,
            status=Match.Status.ACTIVE,
            matched_at=self.now + timedelta(hours=2),
            last_evaluated_at=self.now + timedelta(hours=2),
        )

        next_digest_at = self.now + timedelta(days=1)
        queue_profile_alerts(now=next_digest_at)
        second = Alert.objects.exclude(pk=first.pk).get()
        self.assertEqual(second.kind, Alert.Kind.DIGEST)
        self.assertEqual(second.items.count(), 1)
        self.assertEqual(second.items.get().match_id, later_match.pk)

    def test_starter_reuses_a_retryable_digest_instead_of_creating_another(self):
        queue_profile_alerts(now=self.now)
        first = Alert.objects.get()
        first.status = Alert.Status.FAILED
        first.attempt_count = 1
        first.save(update_fields=["status", "attempt_count", "updated_at"])

        later_notice = Notice.objects.create(
            sam_notice_id="ALERT-3",
            title="Cloud hosting services",
            notice_type="Solicitation",
            ui_link="https://sam.gov/opp/example-3/view",
        )
        later_match = Match.objects.create(
            profile=self.profile,
            notice=later_notice,
            status=Match.Status.ACTIVE,
            matched_at=self.now + timedelta(days=1),
            last_evaluated_at=self.now + timedelta(days=1),
        )

        queue_profile_alerts(now=self.now + timedelta(days=1))
        self.assertEqual(Alert.objects.count(), 2)
        first.refresh_from_db()
        self.assertEqual(first.items.count(), 1)
        next_digest = Alert.objects.exclude(pk=first.pk).get()
        self.assertEqual(next_digest.kind, Alert.Kind.DIGEST)
        self.assertEqual(list(next_digest.items.values_list("match_id", flat=True)), [later_match.pk])

    def test_pro_urgent_alerts_catch_up_after_a_delivery_gap(self):
        self.notice.response_deadline = self.now + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        queue_profile_alerts(now=self.now)
        first = Alert.objects.get()
        first.status = Alert.Status.SENT
        first.sent_at = self.now
        first.save(update_fields=["status", "sent_at", "updated_at"])

        later_notice = Notice.objects.create(
            sam_notice_id="ALERT-4",
            title="Managed IT services",
            notice_type="Solicitation",
            ui_link="https://sam.gov/opp/example-4/view",
            response_deadline=self.now + timedelta(days=1, hours=47),
        )
        later_match = Match.objects.create(
            profile=self.profile,
            notice=later_notice,
            status=Match.Status.ACTIVE,
            matched_at=self.now + timedelta(hours=2),
            last_evaluated_at=self.now + timedelta(hours=2),
        )

        queue_profile_alerts(now=self.now + timedelta(days=1))
        second = Alert.objects.exclude(pk=first.pk).get()
        self.assertEqual(second.kind, Alert.Kind.URGENT)
        self.assertEqual(second.items.get().match_id, later_match.pk)

    def test_reactivated_pro_match_gets_a_new_urgent_alert(self):
        self.notice.response_deadline = self.now + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        queue_profile_alerts(now=self.now)
        first = Alert.objects.get()
        first.status = Alert.Status.SENT
        first.sent_at = self.now
        first.save(update_fields=["status", "sent_at", "updated_at"])

        self.match.status = Match.Status.NO_LONGER_MATCHES
        self.match.save(update_fields=["status", "updated_at"])
        reactivated_at = self.now + timedelta(days=2)
        self.notice.response_deadline = reactivated_at + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        evaluate_and_sync_match(self.profile, self.notice, now=reactivated_at)
        self.match.refresh_from_db()
        self.assertEqual(self.match.matched_at, reactivated_at)

        queue_profile_alerts(now=reactivated_at)
        second = Alert.objects.exclude(pk=first.pk).get()
        self.assertNotEqual(second.idempotency_key, first.idempotency_key)
        self.assertEqual(second.items.get().match_id, self.match.pk)


    def test_notifications_disabled_prevents_alert_creation(self):
        self.user.email_notifications_enabled = False
        self.user.save(update_fields=["email_notifications_enabled"])
        queue_profile_alerts(now=self.now)
        self.assertEqual(Alert.objects.count(), 0)

    def test_queued_alert_is_cancelled_after_user_unsubscribes(self):
        queue_profile_alerts(now=self.now)
        self.user.email_notifications_enabled = False
        self.user.save(update_fields=["email_notifications_enabled"])
        sent = []

        result = deliver_pending_alerts(now=self.now, sender=lambda alert: sent.append(alert.pk))

        alert = Alert.objects.get()
        self.assertEqual(sent, [])
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(alert.status, Alert.Status.CANCELLED)

    def test_queued_alert_is_cancelled_after_profile_is_archived(self):
        queue_profile_alerts(now=self.now)
        self.profile.is_active = False
        self.profile.archived_at = self.now
        self.profile.save(update_fields=["is_active", "archived_at", "updated_at"])
        sent = []

        result = deliver_pending_alerts(now=self.now, sender=lambda alert: sent.append(alert.pk))

        alert = Alert.objects.get()
        self.assertEqual(sent, [])
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(alert.status, Alert.Status.CANCELLED)

    def test_queued_alert_is_cancelled_when_all_matches_are_withdrawn(self):
        queue_profile_alerts(now=self.now)
        self.match.status = Match.Status.WITHDRAWN
        self.match.save(update_fields=["status", "updated_at"])
        sent = []

        result = deliver_pending_alerts(now=self.now, sender=lambda alert: sent.append(alert.pk))

        alert = Alert.objects.get()
        self.assertEqual(sent, [])
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(alert.status, Alert.Status.CANCELLED)

    def test_email_body_omits_withdrawn_matches_when_other_matches_remain(self):
        queue_profile_alerts(now=self.now)
        alert = Alert.objects.get()
        later_notice = Notice.objects.create(
            sam_notice_id="ALERT-5",
            title="Active cloud migration opportunity",
            notice_type="Solicitation",
            ui_link="https://sam.gov/opp/example-5/view",
        )
        later_match = Match.objects.create(
            profile=self.profile,
            notice=later_notice,
            status=Match.Status.ACTIVE,
            matched_at=self.now + timedelta(minutes=1),
            last_evaluated_at=self.now + timedelta(minutes=1),
        )
        AlertItem.objects.create(alert=alert, match=later_match)
        self.match.status = Match.Status.WITHDRAWN
        self.match.save(update_fields=["status", "updated_at"])

        _, html_body, text_body = _email_content(alert)

        self.assertNotIn("IT modernization services", html_body)
        self.assertNotIn("IT modernization services", text_body)
        self.assertIn("Active cloud migration opportunity", html_body)
        self.assertIn("Active cloud migration opportunity", text_body)


    def test_missing_email_provider_credentials_leave_alert_pending(self):
        queue_profile_alerts(now=self.now)
        with patch.dict("os.environ", {}, clear=True):
            result = deliver_pending_alerts(now=self.now)
        alert = Alert.objects.get()
        self.assertEqual(result["skipped"], 1)
        self.assertEqual(alert.status, Alert.Status.PENDING)
        self.assertEqual(alert.attempt_count, 0)

    def test_resend_request_uses_idempotency_key_and_confirms_acceptance(self):
        queue_profile_alerts(now=self.now)
        alert = Alert.objects.get()
        captured = {}

        def fake_open(request, timeout):
            captured["authorization"] = request.get_header("Authorization")
            captured["idempotency"] = next((value for key, value in request.header_items() if key.lower() == "idempotency-key"), None)
            captured["payload"] = json.loads(request.data.decode())
            class Response:
                status = 200
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def read(self): return b'{"id":"email_test_123"}'
            return Response()

        with patch.dict("os.environ", {"BIDPULSE_BASE_URL": "https://brassfern.example"}):
            message_id = send_resend_email(
                alert, api_key="unit-test-key", from_email="alerts@example.com", opener=fake_open
            )
        self.assertEqual(message_id, "email_test_123")
        self.assertEqual(captured["authorization"], "Bearer unit-test-key")
        self.assertEqual(captured["idempotency"], alert.idempotency_key)
        self.assertEqual(captured["payload"]["to"], ["owner@example.com"])
        self.assertIn("IT modernization", captured["payload"]["text"])
        headers = captured["payload"]["headers"]
        self.assertEqual(headers["List-Unsubscribe-Post"], "List-Unsubscribe=One-Click")
        self.assertIn("/one-click/", headers["List-Unsubscribe"])
        self.assertIn("https://brassfern.example/", headers["List-Unsubscribe"])



    @override_settings(
        EMAIL_BACKEND="core.email_backend.SendlibertyEmailBackend",
        DEFAULT_FROM_EMAIL="Brassfern <sender@gmail.com>",
    )
    @patch.dict(
        "os.environ",
        {"SL_API_KEY": "test-key", "SL_FROM": "sender@gmail.com"},
        clear=True,
    )
    @patch("core.alerts.send_sendliberty_email")
    def test_default_delivery_selects_sendliberty_when_configured(self, sender):
        queue_profile_alerts(now=self.now)

        result = deliver_pending_alerts(now=self.now)

        alert = Alert.objects.get()
        sender.assert_called_once_with(alert)
        self.assertEqual(result["sent"], 1)
        alert.refresh_from_db()
        self.assertEqual(alert.status, Alert.Status.SENT)

    @override_settings(
        EMAIL_BACKEND="core.email_backend.SendlibertyEmailBackend",
        DEFAULT_FROM_EMAIL="Brassfern <sender@gmail.com>",
    )
    @patch.dict(
        "os.environ",
        {"SL_API_KEY": "test-key", "SL_FROM": "sender@gmail.com"},
        clear=True,
    )
    @patch("core.alerts.EmailMultiAlternatives")
    def test_sendliberty_alert_uses_brassfern_sender_and_copy(self, email_message):
        queue_profile_alerts(now=self.now)
        alert = Alert.objects.get()
        email_message.return_value.send.return_value = 1

        send_sendliberty_email(alert)

        kwargs = email_message.call_args.kwargs
        self.assertEqual(kwargs["from_email"], "Brassfern <sender@gmail.com>")
        self.assertEqual(kwargs["to"], ["owner@example.com"])
        self.assertIn("Brassfern", kwargs["subject"])
        html_body = email_message.return_value.attach_alternative.call_args.args[0]
        self.assertIn("Brassfern", html_body)


    def test_future_scheduled_alert_is_not_delivered_early(self):
        alert = Alert.objects.create(
            profile=self.profile,
            kind=Alert.Kind.URGENT,
            idempotency_key="future-alert",
            recipient_email="owner@example.com",
            scheduled_for=self.now + timedelta(hours=1),
        )
        AlertItem.objects.create(alert=alert, match=self.match)
        called = []
        result = deliver_pending_alerts(
            now=self.now, sender=lambda item: called.append(item.id)
        )
        alert.refresh_from_db()
        self.assertEqual(called, [])
        self.assertEqual(result["sent"], 0)
        self.assertEqual(alert.status, Alert.Status.PENDING)
        self.assertEqual(alert.attempt_count, 0)

    def test_unsafe_notice_link_falls_back_to_sam_gov(self):
        queue_profile_alerts(now=self.now)
        alert = Alert.objects.get()
        self.notice.ui_link = "javascript:alert(1)"
        self.notice.save(update_fields=["ui_link"])
        _, html_body, _ = _email_content(alert)
        self.assertNotIn("javascript:", html_body)
        self.assertIn("https://sam.gov/search/", html_body)

    def test_unexpected_delivery_exception_is_redacted(self):
        queue_profile_alerts(now=self.now)
        alert = Alert.objects.get()

        def fail(_):
            raise RuntimeError("Bearer do-not-store-this-secret")

        result = deliver_pending_alerts(now=self.now, sender=fail)
        alert.refresh_from_db()
        self.assertEqual(result["failed"], 1)
        self.assertNotIn("do-not-store-this-secret", alert.last_error)
        self.assertIn("RuntimeError", alert.last_error)


    def test_pro_urgent_window_includes_47_hours_but_excludes_49_hours(self):
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        self.notice.response_deadline = self.now + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        later_notice = Notice.objects.create(
            sam_notice_id="ALERT-47-49", title="Later deadline",
            notice_type="Solicitation", response_deadline=self.now + timedelta(hours=49),
        )
        later_match = Match.objects.create(
            profile=self.profile, notice=later_notice, status=Match.Status.ACTIVE,
            matched_at=self.now, last_evaluated_at=self.now,
        )

        queue_profile_alerts(now=self.now)

        urgent = Alert.objects.get(kind=Alert.Kind.URGENT)
        digest = Alert.objects.get(kind=Alert.Kind.DIGEST)
        self.assertEqual(urgent.items.get().match_id, self.match.pk)
        self.assertEqual(list(digest.items.values_list("match_id", flat=True)), [later_match.pk])

    def test_starter_never_gets_urgent_even_with_47_hour_deadline(self):
        self.notice.response_deadline = self.now + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])

        queue_profile_alerts(now=self.now)

        self.assertFalse(Alert.objects.filter(kind=Alert.Kind.URGENT).exists())
        self.assertEqual(Alert.objects.get(kind=Alert.Kind.DIGEST).items.count(), 1)

    def test_thirty_nonurgent_matches_create_one_digest_and_cover_all_items(self):
        for index in range(2, 31):
            notice = Notice.objects.create(
                sam_notice_id=f"ALERT-BULK-{index}",
                title=f"Bulk opportunity {index}",
                notice_type="Solicitation",
            )
            Match.objects.create(
                profile=self.profile, notice=notice, status=Match.Status.ACTIVE,
                matched_at=self.now - timedelta(days=2), last_evaluated_at=self.now,
            )

        result = queue_profile_alerts(now=self.now)

        self.assertEqual(result["alerts_created"], 1)
        self.assertEqual(Alert.objects.count(), 1)
        digest = Alert.objects.get(kind=Alert.Kind.DIGEST)
        self.assertEqual(digest.items.count(), 30)
        _, html_body, text_body = _email_content(digest)
        self.assertEqual(html_body.count('data-listing="1"'), 25)
        self.assertIn("5 more opportunities", html_body)
        self.assertIn("5 more opportunities", text_body)

    def test_match_older_than_24_hours_is_still_included(self):
        self.match.matched_at = self.now - timedelta(days=3)
        self.match.save(update_fields=["matched_at"])

        queue_profile_alerts(now=self.now)

        digest = Alert.objects.get(kind=Alert.Kind.DIGEST)
        self.assertTrue(digest.items.filter(match=self.match).exists())
        result = deliver_pending_alerts(now=self.now, sender=lambda alert: None)
        digest.refresh_from_db()
        self.assertEqual(result["sent"], 1)
        self.assertEqual(digest.status, Alert.Status.SENT)

    def test_urgent_sent_first_is_not_repeated_in_next_digest(self):
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        self.notice.response_deadline = self.now + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        queue_profile_alerts(now=self.now)
        urgent = Alert.objects.get(kind=Alert.Kind.URGENT)
        result = deliver_pending_alerts(now=self.now, sender=lambda alert: None)
        self.assertEqual(result["sent"], 1)

        queue_profile_alerts(now=self.now + timedelta(days=1))

        self.assertEqual(Alert.objects.filter(kind=Alert.Kind.URGENT).count(), 1)
        self.assertFalse(Alert.objects.filter(kind=Alert.Kind.DIGEST).exists())
        urgent.refresh_from_db()
        self.assertEqual(urgent.status, Alert.Status.SENT)

    def test_digest_sent_first_does_not_block_later_urgent_alert(self):
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        self.notice.response_deadline = self.now + timedelta(days=3)
        self.notice.save(update_fields=["response_deadline"])
        queue_profile_alerts(now=self.now)
        digest = Alert.objects.get(kind=Alert.Kind.DIGEST)
        deliver_pending_alerts(now=self.now, sender=lambda alert: None)
        digest.refresh_from_db()
        self.assertEqual(digest.status, Alert.Status.SENT)

        later = self.now + timedelta(hours=1)
        self.notice.response_deadline = later + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        queue_profile_alerts(now=later)

        urgent = Alert.objects.get(kind=Alert.Kind.URGENT)
        self.assertEqual(urgent.items.get().match_id, self.match.pk)

    def test_queued_urgent_is_cancelled_when_deadline_moves_outside_48_hours(self):
        Subscription.objects.create(
            user=self.user, plan=Subscription.Plan.PRO, status=Subscription.Status.ACTIVE
        )
        self.notice.response_deadline = self.now + timedelta(hours=47)
        self.notice.save(update_fields=["response_deadline"])
        queue_profile_alerts(now=self.now)
        urgent = Alert.objects.get(kind=Alert.Kind.URGENT)

        self.notice.response_deadline = self.now + timedelta(hours=49)
        self.notice.save(update_fields=["response_deadline"])
        queue_profile_alerts(now=self.now)

        urgent.refresh_from_db()
        self.assertEqual(urgent.status, Alert.Status.CANCELLED)

    def test_retry_after_delivery_failure_sends_same_alert(self):
        queue_profile_alerts(now=self.now)
        alert = Alert.objects.get(kind=Alert.Kind.DIGEST)

        def fail(_):
            raise RuntimeError("temporary provider outage")

        first = deliver_pending_alerts(now=self.now, sender=fail)
        alert.refresh_from_db()
        self.assertEqual(first["failed"], 1)
        self.assertEqual(alert.status, Alert.Status.FAILED)
        self.assertEqual(alert.attempt_count, 1)

        second = deliver_pending_alerts(now=self.now, sender=lambda item: None)
        alert.refresh_from_db()
        self.assertEqual(second["sent"], 1)
        self.assertEqual(alert.status, Alert.Status.SENT)
        self.assertEqual(alert.attempt_count, 2)

    def test_exhausted_failed_digest_is_not_treated_as_sent(self):
        queue_profile_alerts(now=self.now)
        first = Alert.objects.get(kind=Alert.Kind.DIGEST)
        first.status = Alert.Status.FAILED
        first.attempt_count = 5
        first.save(update_fields=["status", "attempt_count", "updated_at"])

        queue_profile_alerts(now=self.now + timedelta(days=1))

        next_digest = Alert.objects.exclude(pk=first.pk).get()
        self.assertEqual(next_digest.kind, Alert.Kind.DIGEST)
        self.assertTrue(next_digest.items.filter(match=self.match).exists())


    def test_daily_digest_is_not_released_before_0800_local(self):
        before_release = self.now - timedelta(hours=3)
        result = queue_profile_alerts(now=before_release)
        self.assertEqual(result["alerts_created"], 0)
        self.assertFalse(Alert.objects.exists())

        release_time = self.now - timedelta(hours=2)
        result = queue_profile_alerts(now=release_time)
        digest = Alert.objects.get(kind=Alert.Kind.DIGEST)
        self.assertEqual(result["alerts_created"], 1)
        self.assertEqual(
            digest.scheduled_for,
            datetime(2026, 12, 23, 13, 0, tzinfo=dt_timezone.utc),
        )

    def test_digest_items_are_not_added_after_first_send_attempt(self):
        queue_profile_alerts(now=self.now)
        digest = Alert.objects.get(kind=Alert.Kind.DIGEST)
        first = deliver_pending_alerts(
            now=self.now, sender=lambda alert: (_ for _ in ()).throw(RuntimeError("temporary"))
        )
        self.assertEqual(first["failed"], 1)
        original_count = digest.items.count()

        later_notice = Notice.objects.create(
            sam_notice_id="ALERT-AFTER-ATTEMPT", title="Late discovery",
            notice_type="Solicitation",
        )
        later_match = Match.objects.create(
            profile=self.profile, notice=later_notice, status=Match.Status.ACTIVE,
            matched_at=self.now + timedelta(minutes=10),
            last_evaluated_at=self.now + timedelta(minutes=10),
        )
        queue_profile_alerts(now=self.now + timedelta(minutes=15))

        digest.refresh_from_db()
        self.assertEqual(digest.items.count(), original_count)
        self.assertFalse(digest.items.filter(match=later_match).exists())

    def test_inactive_notice_is_not_added_to_digest(self):
        self.notice.is_active = False
        self.notice.save(update_fields=["is_active"])

        queue_profile_alerts(now=self.now)

        self.assertFalse(Alert.objects.exists())


    def test_unattempted_digest_keeps_earlier_items_when_new_matches_arrive(self):
        queue_profile_alerts(now=self.now)
        digest = Alert.objects.get(kind=Alert.Kind.DIGEST)
        later_notice = Notice.objects.create(
            sam_notice_id="ALERT-APPEND", title="Later same-day match",
            notice_type="Solicitation",
        )
        later_match = Match.objects.create(
            profile=self.profile, notice=later_notice, status=Match.Status.ACTIVE,
            matched_at=self.now + timedelta(minutes=10),
            last_evaluated_at=self.now + timedelta(minutes=10),
        )

        queue_profile_alerts(now=self.now + timedelta(minutes=15))

        digest.refresh_from_db()
        self.assertEqual(digest.items.count(), 2)
        self.assertTrue(digest.items.filter(match=self.match).exists())
        self.assertTrue(digest.items.filter(match=later_match).exists())
