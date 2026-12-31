import csv
import os
import tempfile
from datetime import timedelta
from io import BytesIO, StringIO
from unittest.mock import patch
from urllib.error import URLError

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core.alerts import queue_profile_alerts
from core.backfill import queue_profile_backfill, run_profile_backfill
from core.management.commands.import_sam_csv import download
from core.models import (
    Alert, ApiRequestBudget, ClientProfile, IngestionRun, Match, Notice, NoticeVersion,
    PollingState, ProfileFilter, Subscription, User,
)
from core.notice_data import parse_deadline
from core.sam_csv import FEED_KEY, REQUIRED_COLUMNS, SamCsvError, import_file
from core.sam_gov import (
    DAILY_REQUEST_LIMIT, SamGovBudgetError, _fetch_page, ingest_opportunities,
    requests_left, upsert_sam_notice,
)

COLUMNS = sorted(REQUIRED_COLUMNS)


def today():
    return timezone.now().date()


def deadline_text():
    return f"{today() + timedelta(days=30)}T17:00:00-05:00"


def csv_row(notice_id="N-1", **overrides):
    row = {
        "NoticeId": notice_id, "Title": "Cloud support services", "Sol#": "ABC-1",
        "Department/Ind.Agency": "DEPT OF DEFENSE", "Sub-Tier": "ARMY", "Office": "W123",
        "PostedDate": f"{today()} 08:00:00", "Type": "Solicitation", "BaseType": "Solicitation",
        "SetASideCode": "", "SetASide": "", "ResponseDeadLine": deadline_text(),
        "NaicsCode": "541512", "Active": "Yes", "Link": "https://sam.gov/opp/x/view",
        "Description": "Migration work, including café cabling.",
    }
    row.update(overrides)
    return row


def api_payload(notice_id="N-1", **overrides):
    data = {
        "noticeId": notice_id, "title": "Cloud support services", "solicitationNumber": "ABC-1",
        "fullParentPathName": "DEPT OF DEFENSE.ARMY.W123", "type": "Solicitation",
        "baseType": "Solicitation", "postedDate": str(today()),
        "responseDeadLine": deadline_text(), "naicsCode": "541512", "active": "Yes",
        "uiLink": "https://sam.gov/opp/x/view",
        "description": "https://api.sam.gov/opp/noticedesc?id=N-1",
    }
    data.update(overrides)
    return data


class DailyFileTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="csv-user", email="csv@example.com", password="test-pass-123",
            email_verified_at=timezone.now(),
        )
        self.profile = ClientProfile.objects.create(user=self.user, name="IT")
        ProfileFilter.objects.create(
            profile=self.profile, filter_type=ProfileFilter.FilterType.INCLUDE_KEYWORD,
            value="cloud",
        )
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "daily.csv")
        minimum = patch("core.sam_csv.MIN_FIRST_IMPORT_ROWS", 1)
        minimum.start()
        self.addCleanup(minimum.stop)

    def load(self, *rows, snapshot_at=None):
        with open(self.path, "w", encoding="cp1252", newline="") as handle:
            writer = csv.DictWriter(handle, COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
        return import_file(self.path, snapshot_at=snapshot_at or timezone.now())

    def assert_single_copy(self):
        self.assertEqual(Notice.objects.count(), 1)
        self.assertEqual(NoticeVersion.objects.count(), 1)
        self.assertEqual(Match.objects.count(), 1)

    def test_api_then_older_file_keeps_api_data_and_adds_description(self):
        upsert_sam_notice(api_payload(title="Cloud support services, amended"))
        self.load(csv_row(), snapshot_at=timezone.now() - timedelta(hours=5))
        notice = Notice.objects.get()
        self.assertEqual(notice.title, "Cloud support services, amended")
        self.assertIn("café", notice.description)
        self.assert_single_copy()

    def test_file_then_api_is_not_an_amendment(self):
        self.load(csv_row())
        upsert_sam_notice(api_payload())
        self.assertIn("café", Notice.objects.get().description)
        self.assert_single_copy()

    def test_newer_file_change_adds_one_version(self):
        self.load(csv_row())
        self.load(csv_row(Title="Cloud support services v2"))
        self.load(csv_row(Title="Cloud support services v2"))
        self.assertEqual(NoticeVersion.objects.count(), 2)
        self.assertEqual(Match.objects.count(), 1)

    def test_blank_values_in_the_file_erase_nothing(self):
        self.load(csv_row())
        self.load(csv_row(Title="Cloud support services v2", NaicsCode="", Description=""))
        notice = Notice.objects.get()
        self.assertEqual(notice.naics_code, "541512")
        self.assertIn("caf\u00e9", notice.description)

    def test_history_matches_for_a_new_profile_send_no_urgent_emails(self):
        soon = f"{today() + timedelta(days=1)}T23:00:00-05:00"
        self.load(*[csv_row(f"N-{i}", ResponseDeadLine=soon) for i in range(5)])
        Subscription.objects.create(user=self.user, plan="pro", status="active")
        late = ClientProfile.objects.create(user=self.user, name="Late")
        ProfileFilter.objects.create(profile=late, filter_type="include_keyword", value="cloud")
        run_profile_backfill(queue_profile_backfill(late))
        queue_profile_alerts(now=timezone.now().replace(hour=15, minute=0))
        self.assertFalse(Alert.objects.filter(profile=late, kind=Alert.Kind.URGENT).exists())
        self.assertEqual(Alert.objects.get(profile=late).items.count(), 5)

    def test_new_notice_still_sends_an_urgent_email(self):
        Subscription.objects.create(user=self.user, plan="pro", status="active")
        self.load(csv_row("OLD"))
        # 24 hours from now, so the result does not depend on the time the test runs.
        soon = (timezone.now() + timedelta(hours=24)).isoformat(timespec="seconds")
        upsert_sam_notice(api_payload("NEW", responseDeadLine=soon))
        queue_profile_alerts()
        self.assertEqual(Alert.objects.filter(kind=Alert.Kind.URGENT).count(), 1)

    def test_bad_rows_do_not_damage_a_stored_notice(self):
        filler = [csv_row(f"F-{i}") for i in range(100)]
        self.load(csv_row(), *filler)
        for field in ("Title", "Type", "Active", "ResponseDeadLine", "PostedDate"):
            self.load(csv_row(**{field: ""}), *filler)
        notice = Notice.objects.get(sam_notice_id="N-1")
        self.assertEqual((notice.title, notice.notice_type), ("Cloud support services", "Solicitation"))
        self.assertIsNotNone(notice.response_deadline)
        self.assertEqual(notice.posted_date, today())
        self.assertEqual(Match.objects.get(notice=notice).status, Match.Status.ACTIVE)

    def test_short_first_file_keeps_the_next_import_silent(self):
        with patch("core.sam_csv.MIN_FIRST_IMPORT_ROWS", 10):
            with self.assertRaisesRegex(SamCsvError, "incomplete"):
                self.load(csv_row())
            self.load(*[csv_row(f"N-{i}") for i in range(12)])
        self.assertFalse(Match.objects.filter(alerts_suppressed=False).exists())

    def test_broken_api_record_does_not_block_the_page(self):
        page = {"totalRecords": 2, "opportunitiesData": [api_payload(noticeId=""), api_payload("OK")]}
        with patch("core.sam_gov._fetch_page", return_value=page):
            run = ingest_opportunities(today(), today(), api_key="key", limit=2)
        self.assertEqual(run.status, IngestionRun.Status.SUCCEEDED)
        self.assertEqual(Notice.objects.get().sam_notice_id, "OK")
        self.assertIn("Skipped 1", run.error_detail)

    def test_first_import_sends_nothing_but_later_notices_do(self):
        self.load(csv_row())
        self.assertTrue(Match.objects.get().alerts_suppressed)
        # 15:00 UTC is always after the 08:00 digest hour in New York.
        later = (timezone.now() + timedelta(days=1)).replace(hour=15, minute=0)
        queue_profile_alerts(now=later)
        self.assertEqual(Alert.objects.count(), 0)
        self.load(csv_row(), csv_row("N-2"))
        self.assertFalse(Match.objects.get(notice__sam_notice_id="N-2").alerts_suppressed)
        queue_profile_alerts(now=later)
        self.assertEqual(Alert.objects.get().items.count(), 1)

    def test_only_recent_supported_types_are_created(self):
        self.load(
            csv_row("A", Type="Combined Synopsis/Solicitation"),
            csv_row("B", Type="Presolicitation"),
            csv_row("C", Type="Award Notice"),
            csv_row("D", PostedDate=f"{today() - timedelta(days=120)} 00:00:00"),
        )
        self.assertEqual(set(Notice.objects.values_list("sam_notice_id", flat=True)), {"A", "B"})
        self.assertEqual(Notice.objects.get(sam_notice_id="A").notice_type,
                         "Combined Synopsis/Solicitation")
        self.assertEqual(Match.objects.count(), 2)

    def test_missing_rows_and_broken_files_withdraw_nothing(self):
        self.load(csv_row(), csv_row("N-2"))
        self.load(csv_row())
        with open(self.path, "w") as handle:
            handle.write("<html>error</html>\n")
        with self.assertRaises(SamCsvError):
            import_file(self.path, snapshot_at=timezone.now())
        self.assertEqual(Notice.objects.filter(is_active=True).count(), 2)
        self.assertEqual(Match.objects.filter(status=Match.Status.ACTIVE).count(), 2)
        self.assertIsNone(PollingState.objects.get(feed_key=FEED_KEY).lease_expires_at)

    def test_incomplete_download_is_rejected(self):
        class Response(BytesIO):
            headers = {"Content-Length": "100", "Last-Modified": "Sun, 27 Dec 2026 04:30:00 GMT"}

        with self.assertRaisesRegex(SamCsvError, "Incomplete"):
            download(self.path, opener=lambda request, timeout: Response(b"short"))


class DeadlineRuleTests(TestCase):
    def test_times_without_a_zone_use_both_extremes(self):
        deadline = parse_deadline("2027-01-10T17:00:00")
        self.assertEqual(deadline.expires.utcoffset(), timedelta(hours=-12))
        self.assertEqual(deadline.urgent.utcoffset(), timedelta(hours=14))
        stated = parse_deadline("2027-01-10T17:00:00-05:00")
        self.assertEqual(stated.expires, stated.urgent)

    def test_label_never_invents_a_time_or_zone(self):
        notice = Notice(deadline_text="2027-01-10")
        self.assertEqual(notice.source_deadline_label, "2027-01-10")
        notice.deadline_text = "2027-01-10T17:00:00"
        self.assertEqual(notice.source_deadline_label,
                         "2027-01-10 17:00:00 (timezone not stated)")
        notice.deadline_text = "2027-01-10T17:00:00Z"
        self.assertEqual(notice.source_deadline_label, "")


class RequestBudgetTests(TestCase):
    def fetch(self, opener):
        return _fetch_page("key", today(), today(), 0, 250, opener=opener)

    def test_retries_count_and_the_seventh_request_is_never_sent(self):
        calls = []

        def failing(request, timeout):
            calls.append(request.full_url)
            raise URLError("down")

        with patch("core.sam_gov.time.sleep"):
            for _ in range(3):
                with self.assertRaises(Exception):
                    self.fetch(failing)
            with self.assertRaises(SamGovBudgetError):
                self.fetch(failing)
        self.assertEqual(len(calls), DAILY_REQUEST_LIMIT)
        self.assertEqual(requests_left(), 0)
        self.assertIn("ptype=p&ptype=o&ptype=k", calls[0])

    def test_used_up_budget_is_not_an_ingestion_failure(self):
        ApiRequestBudget.objects.create(day=today(), used=DAILY_REQUEST_LIMIT)
        run = ingest_opportunities(today(), today(), api_key="key")
        self.assertEqual(run.status, IngestionRun.Status.PARTIAL)
        self.assertEqual(PollingState.objects.get(feed_key=run.feed_key).failure_count, 0)

    def test_cycle_does_not_start_a_sweep_it_cannot_finish(self):
        ApiRequestBudget.objects.create(day=today(), used=DAILY_REQUEST_LIMIT - 2)
        out = StringIO()
        with patch("core.sam_gov._fetch_page") as fetch:
            call_command("bidpulse_cycle", "--skip-backfills", "--skip-alerts", stdout=out)
        fetch.assert_not_called()
        self.assertIn("poll skipped", out.getvalue())
