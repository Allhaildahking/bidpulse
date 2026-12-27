import json
from email.utils import format_datetime
from datetime import date
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from core.models import IngestionRun, Notice, NoticeVersion, PollingState
from core.sam_gov import SamGovError, SamGovRateLimitError, _fetch_page, _safe_sam_url, ingest_opportunities, normalize_sam_notice, upsert_sam_notice


def sample_payload(notice_id="SAM-1", **overrides):
    data = {
        "noticeId": notice_id, "title": "IT support services", "solicitationNumber": "ABC-123",
        "fullParentPathName": "DEPARTMENT OF DEFENSE.ARMY", "subtier": "DEPARTMENT OF DEFENSE", "type": "Solicitation",
        "baseType": "Solicitation", "postedDate": "2026-12-20",
        "responseDeadLine": "2027-01-20T17:00:00Z", "naicsCode": "541512",
        "active": "Yes", "uiLink": "https://sam.gov/opp/example/view",
        "description": "https://sam.gov/api/prod/opportunities/v1/noticedesc?noticeid=SAM-1",
        "setAside": "", "setAsideCode": "",
    }
    data.update(overrides)
    return data


class SamGovNormalizationTests(TestCase):
    def test_maps_fields_and_preserves_raw_payload(self):
        normalized = normalize_sam_notice(sample_payload())
        self.assertEqual(normalized["notice_type"], "Solicitation")
        self.assertEqual(normalized["agency_name"], "DEPARTMENT OF DEFENSE.ARMY")
        self.assertEqual(normalized["deadline_status"], Notice.DeadlineStatus.VALID)
        self.assertEqual(normalized["latest_payload"]["noticeId"], "SAM-1")

    def test_full_parent_path_is_preserved_as_the_agency_hierarchy(self):
        payload = sample_payload(
            fullParentPathName="GENERAL SERVICES ADMINISTRATION.FEDERAL ACQUISITION SERVICE.GSA/FAS CENTER FOR IT SCHEDULE PROG",
            department="Deprecated department value",
            subtier="Deprecated subtier value",
        )
        normalized = normalize_sam_notice(payload)
        self.assertEqual(
            normalized["agency_name"],
            "GENERAL SERVICES ADMINISTRATION.FEDERAL ACQUISITION SERVICE.GSA/FAS CENTER FOR IT SCHEDULE PROG",
        )

    def test_deadline_before_posted_date_is_invalid(self):
        normalized = normalize_sam_notice(sample_payload(responseDeadLine="2026-12-19T10:00:00Z"))
        self.assertEqual(normalized["deadline_status"], Notice.DeadlineStatus.INVALID)

    def test_missing_deadline_is_explicit(self):
        normalized = normalize_sam_notice(sample_payload(responseDeadLine=""))
        self.assertEqual(normalized["deadline_status"], Notice.DeadlineStatus.MISSING)

    def test_malformed_deadline_is_invalid_not_missing(self):
        normalized = normalize_sam_notice(sample_payload(responseDeadLine="not-a-date"))
        self.assertEqual(normalized["deadline_status"], Notice.DeadlineStatus.INVALID)

    def test_upsert_is_idempotent_and_versions_material_changes(self):
        first, created = upsert_sam_notice(sample_payload())
        second, created_again = upsert_sam_notice(sample_payload())
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Notice.objects.count(), 1)
        self.assertEqual(NoticeVersion.objects.count(), 1)
        upsert_sam_notice(sample_payload(title="Updated IT support"))
        self.assertEqual(NoticeVersion.objects.count(), 2)
        self.assertEqual(Notice.objects.get().title, "Updated IT support")


class SamGovIngestionTests(TestCase):
    def test_paginates_by_page_index_and_completes_short_final_page(self):
        pages = [
            {"totalRecords": 3, "opportunitiesData": [sample_payload("SAM-1"), sample_payload("SAM-2")]},
            {"totalRecords": 3, "opportunitiesData": [sample_payload("SAM-3")]},
        ]
        requested_offsets = []

        def fake_open(request, timeout):
            offset = int(parse_qs(urlparse(request.full_url).query)["offset"][0])
            requested_offsets.append(offset)
            body = json.dumps(pages[offset]).encode()
            class Response:
                def __enter__(self): return self
                def __exit__(self, *args): pass
                def read(self): return body
            return Response()

        run = ingest_opportunities(
            date(2026, 12, 20), date(2026, 12, 21), api_key="test-key",
            limit=2, max_pages=5, opener=fake_open, sleep=lambda _: None,
        )
        self.assertEqual(requested_offsets, [0, 1])
        self.assertEqual(run.status, IngestionRun.Status.SUCCEEDED)
        self.assertEqual(run.records_seen, 3)
        self.assertEqual(run.notices_created, 3)
        self.assertEqual(Notice.objects.count(), 3)
        state = PollingState.objects.get(feed_key="sam_opportunities_p_o")
        self.assertGreaterEqual(state.next_poll_at, timezone.now())
        self.assertIsNone(state.window_page_size)
        self.assertLessEqual(
            state.next_poll_at,
            timezone.now() + __import__("datetime").timedelta(minutes=5, seconds=1),
        )

    def test_budget_exhaustion_retains_current_page_for_replay(self):
        page = {
            "totalRecords": 2,
            "opportunitiesData": [sample_payload("SAM-1"), sample_payload("SAM-2")],
        }
        with patch("core.sam_gov._fetch_page", return_value=page), patch(
            "core.sam_gov.time.monotonic", side_effect=[0, 1, 2, 3, 31]
        ):
            with self.assertRaisesRegex(SamGovError, "page 0 retained for safe replay"):
                ingest_opportunities(
                    date(2026, 12, 20), date(2026, 12, 21),
                    api_key="test-key", limit=2, max_pages=1, max_seconds=30,
                )
        state = PollingState.objects.get(feed_key="sam_opportunities_p_o")
        self.assertEqual(state.next_offset, 0)
        self.assertEqual(state.window_page_size, 2)
        self.assertEqual(Notice.objects.count(), 1)
        run = IngestionRun.objects.latest("started_at")
        self.assertEqual(run.records_seen, 1)
        self.assertEqual(run.status, IngestionRun.Status.PARTIAL)


    def test_legacy_nonzero_cursor_restarts_window_from_page_zero(self):
        posted_from, posted_to = date(2026, 12, 20), date(2026, 12, 21)
        PollingState.objects.create(
            feed_key="sam_opportunities_p_o",
            window_posted_from=posted_from,
            window_posted_to=posted_to,
            next_offset=20,
            initial_backfill_complete=True,
            catchup_required=True,
        )
        page = {"totalRecords": 2, "opportunitiesData": [sample_payload("LEGACY-1")]}
        with patch("core.sam_gov._fetch_page", return_value=page) as fetch:
            run = ingest_opportunities(
                posted_from, posted_to, api_key="test-key", limit=1, max_pages=1,
            )
        self.assertEqual(run.status, IngestionRun.Status.PARTIAL)
        self.assertEqual(fetch.call_args.args[3], 0)
        state = PollingState.objects.get(feed_key="sam_opportunities_p_o")
        self.assertEqual(state.next_offset, 1)
        self.assertEqual(state.window_page_size, 1)
        self.assertFalse(state.initial_backfill_complete)
        self.assertFalse(state.catchup_required)
        self.assertIsNone(state.lease_expires_at)

    def test_impossible_sam_dates_are_marked_invalid_without_crashing(self):
        normalized = normalize_sam_notice(sample_payload(
            postedDate="2026-02-30",
            responseDeadLine="2026-02-30",
        ))
        self.assertIsNone(normalized["posted_date"])
        self.assertIsNone(normalized["response_deadline"])
        self.assertEqual(normalized["deadline_status"], Notice.DeadlineStatus.INVALID)

    def test_resume_converts_cursor_when_page_size_changes_without_skipping(self):
        posted_from, posted_to = date(2026, 12, 20), date(2026, 12, 21)
        page = {"totalRecords": 4, "opportunitiesData": [sample_payload("SIZE-1")]}
        PollingState.objects.create(
            feed_key="sam_opportunities_p_o",
            window_posted_from=posted_from,
            window_posted_to=posted_to,
            next_offset=1,
            window_page_size=2,
        )
        with patch("core.sam_gov._fetch_page", return_value=page) as fetch:
            run = ingest_opportunities(
                posted_from, posted_to, api_key="test-key", limit=1, max_pages=1,
            )
        self.assertEqual(run.status, IngestionRun.Status.PARTIAL)
        self.assertEqual(fetch.call_args.args[3], 2)
        state = PollingState.objects.get(feed_key="sam_opportunities_p_o")
        self.assertEqual(state.next_offset, 3)
        self.assertEqual(state.window_page_size, 1)
        self.assertIsNone(state.lease_expires_at)

    def test_scheduled_page_size_20_converts_saved_size_10_offset_1_to_page_zero(self):
        posted_from, posted_to = date(2026, 9, 25), date(2026, 12, 23)
        PollingState.objects.create(
            feed_key="sam_opportunities_p_o",
            window_posted_from=posted_from,
            window_posted_to=posted_to,
            next_offset=1,
            window_page_size=10,
        )
        page = {
            "totalRecords": 100,
            "opportunitiesData": [
                sample_payload(f"SIZE-10-TO-20-{index}") for index in range(20)
            ],
        }
        with patch("core.sam_gov._fetch_page", return_value=page) as fetch:
            run = ingest_opportunities(
                posted_from, posted_to, api_key="test-key", limit=20, max_pages=1,
            )
        self.assertEqual(run.status, IngestionRun.Status.PARTIAL)
        self.assertEqual(fetch.call_args.args[3], 0)
        self.assertEqual(fetch.call_args.args[4], 20)
        state = PollingState.objects.get(feed_key="sam_opportunities_p_o")
        self.assertEqual(state.next_offset, 1)
        self.assertEqual(state.window_page_size, 20)
        self.assertEqual(Notice.objects.count(), 20)
        self.assertIsNone(state.lease_expires_at)

    def test_interrupted_page_replays_from_same_page_index(self):
        posted_from, posted_to = date(2026, 12, 20), date(2026, 12, 21)
        page = {
            "totalRecords": 2,
            "opportunitiesData": [sample_payload("REPLAY-1"), sample_payload("REPLAY-2")],
        }
        with patch("core.sam_gov._fetch_page", return_value=page), patch(
            "core.sam_gov.time.monotonic", side_effect=[0, 1, 2, 3, 31]
        ):
            with self.assertRaisesRegex(SamGovError, "page 0 retained for safe replay"):
                ingest_opportunities(
                    posted_from, posted_to, api_key="test-key", limit=2,
                    max_pages=1, max_seconds=30,
                )
        state = PollingState.objects.get(feed_key="sam_opportunities_p_o")
        self.assertEqual(state.next_offset, 0)
        self.assertEqual(Notice.objects.count(), 1)

        with patch("core.sam_gov._fetch_page", return_value=page), patch(
            "core.sam_gov.time.monotonic", return_value=0
        ):
            resumed = ingest_opportunities(
                posted_from, posted_to, api_key="test-key", limit=2,
                max_pages=1, max_seconds=30,
            )
        self.assertEqual(resumed.status, IngestionRun.Status.SUCCEEDED)
        self.assertEqual(Notice.objects.count(), 2)
        self.assertEqual(NoticeVersion.objects.count(), 2)

    def test_stale_running_ingestion_runs_are_recovered_before_new_run(self):
        from datetime import timedelta
        stale = IngestionRun.objects.create(posted_from=date(2026, 12, 1), posted_to=date(2026, 12, 20), started_at=timezone.now() - timedelta(hours=1))
        with patch("core.sam_gov._fetch_page", return_value={"totalRecords": 0, "opportunitiesData": []}):
            run = ingest_opportunities(date(2026, 12, 20), date(2026, 12, 21), api_key="test-key", limit=1, max_pages=1)
        stale.refresh_from_db()
        self.assertEqual(stale.status, IngestionRun.Status.PARTIAL)
        self.assertIsNotNone(stale.completed_at)
        self.assertIn("Recovered stale run", stale.error_detail)
        self.assertEqual(run.status, IngestionRun.Status.SUCCEEDED)

    def test_missing_api_key_fails_without_creating_run(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(SamGovError):
                ingest_opportunities(date(2026, 12, 20), date(2026, 12, 21), api_key="")
        self.assertEqual(IngestionRun.objects.count(), 0)

    def test_rejects_window_over_one_year(self):
        with self.assertRaises(ValueError):
            ingest_opportunities(date(2025, 1, 1), date(2026, 1, 2), api_key="test-key")

    def test_rate_limit_is_not_retried(self):
        def rate_limited(request, timeout):
            raise HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "60"}, None)
        with patch("core.sam_gov.time.sleep") as sleeper:
            with self.assertRaisesRegex(SamGovError, "rate limit"):
                _fetch_page("test-key", date(2026, 12, 20), date(2026, 12, 21), 0, 100, opener=rate_limited)
        sleeper.assert_not_called()

    def test_rate_limit_persists_provider_retry_after_without_losing_cursor(self):
        from datetime import timedelta

        retry_at = (timezone.now() + timedelta(hours=3)).replace(microsecond=0)

        def rate_limited(request, timeout):
            raise HTTPError(
                request.full_url, 429, "Too Many Requests",
                {"Retry-After": format_datetime(retry_at)}, None,
            )

        with self.assertRaises(SamGovRateLimitError):
            ingest_opportunities(
                date(2026, 12, 20), date(2026, 12, 21),
                api_key="test-key", limit=1, max_pages=1,
                opener=rate_limited,
            )

        state = PollingState.objects.get(feed_key="sam_opportunities_p_o")
        self.assertGreaterEqual(state.next_poll_at, retry_at)
        self.assertIsNone(state.lease_expires_at)
        self.assertEqual(state.next_offset, 0)



class SamGovSecurityTests(TestCase):
    def test_only_https_sam_gov_links_are_accepted(self):
        self.assertEqual(_safe_sam_url("https://sam.gov/opp/123/view"), "https://sam.gov/opp/123/view")
        self.assertEqual(_safe_sam_url("https://api.sam.gov/noticedesc"), "https://api.sam.gov/noticedesc")
        self.assertEqual(_safe_sam_url("http://sam.gov/opp/123"), "")
        self.assertEqual(_safe_sam_url("https://attacker.example/redirect"), "")
        self.assertEqual(_safe_sam_url("javascript:alert(1)"), "")

    def test_transport_errors_do_not_echo_api_key(self):
        def failing_open(request, timeout):
            raise URLError("https://api.sam.gov/?api_key=super-secret")

        with patch("core.sam_gov.time.sleep"):
            with self.assertRaises(SamGovError) as caught:
                _fetch_page(
                    "super-secret", date(2026, 12, 20), date(2026, 12, 21),
                    0, 100, opener=failing_open,
                )
        self.assertNotIn("super-secret", str(caught.exception))


    def test_active_ingestion_lease_prevents_overlapping_poll(self):
        PollingState.objects.create(
            feed_key="sam_opportunities_p_o",
            lease_expires_at=timezone.now() + __import__("datetime").timedelta(minutes=5),
        )
        with self.assertRaisesRegex(SamGovError, "already running"):
            ingest_opportunities(
                date(2026, 12, 20), date(2026, 12, 21), api_key="test-key"
            )
        self.assertEqual(IngestionRun.objects.count(), 0)
