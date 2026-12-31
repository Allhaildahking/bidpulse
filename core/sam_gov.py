"""SAM.gov Opportunities Public API v2 ingestion."""
import hashlib
import json
import logging
import os
import time
from datetime import date, datetime, timedelta, timezone as dt_timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from django.db import DataError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from core.matching import evaluate_notice_against_active_profiles
from core.models import ApiRequestBudget, IngestionRun, Notice, NoticeVersion, PollingState
from core.notice_data import canonical_type, fingerprint, materially_changed, parse_deadline

API_URL = "https://api.sam.gov/opportunities/v2/search"
# New key: adding combined notices (k) changes result pages, so old cursors are void.
FEED_KEY = "sam_opportunities_p_o_k"
DAILY_REQUEST_LIMIT = 6
logger = logging.getLogger(__name__)

class SamGovError(Exception):
    pass


class SamGovBudgetError(SamGovError):
    """Our own daily allowance is used up. Not a fault."""


def requests_left(today=None):
    today = today or timezone.now().date()
    used = ApiRequestBudget.objects.filter(day=today).values_list("used", flat=True).first() or 0
    return max(DAILY_REQUEST_LIMIT - used, 0)


@transaction.atomic
def _reserve_request():
    """Count a request before sending it, so crashes and retries are included."""
    today = timezone.now().date()
    ApiRequestBudget.objects.get_or_create(day=today)
    budget = ApiRequestBudget.objects.select_for_update().get(day=today)
    if budget.used >= DAILY_REQUEST_LIMIT:
        raise SamGovBudgetError(f"Daily SAM.gov request budget ({DAILY_REQUEST_LIMIT}) is used up.")
    budget.used += 1
    budget.save(update_fields=["used"])


class SamGovRateLimitError(SamGovError):
    def __init__(self, message, *, retry_at):
        super().__init__(message)
        self.retry_at = retry_at


def _retry_after_datetime(value):
    """Parse Retry-After seconds or HTTP date, with a safe minimum backoff."""
    now = timezone.now()
    retry_at = None
    if value:
        try:
            retry_at = now + timedelta(seconds=max(int(value), 0))
        except (TypeError, ValueError, OverflowError):
            try:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=dt_timezone.utc)
            except (TypeError, ValueError, OverflowError):
                retry_at = None
    return max(retry_at or now + timedelta(minutes=5), now + timedelta(minutes=1))


def _parse_posted_date(value):
    if not value:
        return None
    try:
        return parse_date(str(value)[:10])
    except (TypeError, ValueError, OverflowError):
        return None


def _safe_sam_url(value):
    """Accept only HTTPS URLs on SAM.gov domains for outbound email links."""
    if not value:
        return ""
    try:
        parsed = urlsplit(str(value).strip())
        host = (parsed.hostname or "").lower()
    except ValueError:
        return ""
    if parsed.scheme.lower() != "https" or not (host == "sam.gov" or host.endswith(".sam.gov")):
        return ""
    return str(value).strip()[:2048]


def normalize_sam_notice(payload):
    notice_id = str(payload.get("noticeId") or "").strip()
    if not notice_id:
        raise SamGovError("SAM.gov record is missing noticeId.")
    deadline_raw = payload.get("responseDeadLine") or payload.get("responseDeadline")
    deadline = parse_deadline(deadline_raw)
    posted = _parse_posted_date(payload.get("postedDate"))
    posted_raw = payload.get("postedDate")
    deadline_status = Notice.DeadlineStatus.MISSING if not deadline.expires else Notice.DeadlineStatus.VALID
    if deadline.invalid or (posted_raw and not posted):
        deadline_status = Notice.DeadlineStatus.INVALID
    if deadline.expires and posted and deadline.expires.date() < posted:
        deadline_status = Notice.DeadlineStatus.INVALID

    raw_active = payload.get("active", True)
    active = raw_active if isinstance(raw_active, bool) else str(raw_active).strip().casefold() not in {"false", "no", "0", "inactive"}
    raw_type = str(payload.get("type") or payload.get("baseType") or "").strip()
    # GSA identifies fullParentPathName as the complete L1.L2.L3 hierarchy;
    # department/subtier/office are deprecated response fields.
    agency = (payload.get("fullParentPathName") or payload.get("department") or payload.get("subtier") or "").strip()
    return {
        "sam_notice_id": notice_id,
        "solicitation_number": str(payload.get("solicitationNumber") or "")[:128],
        "title": str(payload.get("title") or "").strip(),
        "agency_name": agency[:512],
        "notice_type": canonical_type(raw_type),
        "base_type": str(payload.get("baseType") or "")[:64],
        "posted_date": posted,
        "response_deadline": deadline.expires,
        "urgent_deadline": deadline.urgent,
        "deadline_text": deadline.text,
        "naics_code": str(payload.get("naicsCode") or "")[:16],
        "is_active": active,
        "ui_link": _safe_sam_url(payload.get("uiLink")),
        "description_url": _safe_sam_url(payload.get("description")),
        "set_aside": str(payload.get("typeOfSetAsideDescription") or payload.get("setAside") or "")[:128],
        "set_aside_code": str(payload.get("typeOfSetAside") or payload.get("setAsideCode") or "")[:32],
        "deadline_status": deadline_status,
        "latest_payload": payload,
        "last_seen_at": timezone.now(),
    }


# The API often leaves these out; keep what the daily file already provided.
KEEP_IF_EMPTY = (
    "title", "notice_type", "posted_date", "solicitation_number", "agency_name",
    "naics_code", "set_aside", "set_aside_code",
)
DEADLINE_FIELDS = ("response_deadline", "urgent_deadline", "deadline_text", "deadline_status")


def keep_known_values(values, notice):
    """A blank from either source never erases something already stored."""
    for field in KEEP_IF_EMPTY:
        values[field] = values[field] or getattr(notice, field)
    if not values["deadline_text"] and notice.response_deadline:
        for field in DEADLINE_FIELDS:
            values[field] = getattr(notice, field)


@transaction.atomic
def upsert_sam_notice(payload):
    values = normalize_sam_notice(payload)
    values["api_seen_at"] = values["last_seen_at"]
    notice, created = Notice.objects.select_for_update().get_or_create(
        sam_notice_id=values["sam_notice_id"], defaults=values
    )
    changed = created
    if not created:
        keep_known_values(values, notice)
        old = {field: getattr(notice, field) for field in values}
        changed = materially_changed(old, values)
        # "description" is not in values: the API only sends a link to it.
        for field, value in values.items():
            setattr(notice, field, value)
        notice.save()

    if changed:
        current = {**values, "description": notice.description}
        NoticeVersion.objects.get_or_create(
            notice=notice, fingerprint=fingerprint(current),
            defaults={"material_data": {"source": "api"}, "raw_payload": payload},
        )
    evaluate_notice_against_active_profiles(notice)
    return notice, created


def _fetch_page(api_key, posted_from, posted_to, offset, limit, opener=urlopen):
    params = {
        "api_key": api_key,
        "postedFrom": posted_from.strftime("%m/%d/%Y"),
        "postedTo": posted_to.strftime("%m/%d/%Y"),
        "ptype": ["p", "o", "k"],
        "limit": limit,
        "offset": offset,
    }
    request = Request(
        f"{API_URL}?{urlencode(params, doseq=True)}",
        headers={"Accept": "application/json", "User-Agent": "Brassfern/1.0"},
    )
    for attempt in range(2):
        _reserve_request()
        started = time.monotonic()
        logger.info(
            "sam_request_start offset=%s limit=%s attempt=%s window=%s..%s",
            offset, limit, attempt + 1, posted_from, posted_to,
        )
        try:
            with opener(request, timeout=12) as response:
                status = getattr(response, "status", None)
                body = response.read()
            logger.info(
                "sam_request_complete offset=%s status=%s bytes=%s elapsed_ms=%s",
                offset, status, len(body), int((time.monotonic() - started) * 1000),
            )
            break
        except HTTPError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            logger.warning(
                "sam_request_http_error offset=%s status=%s attempt=%s elapsed_ms=%s",
                offset, exc.code, attempt + 1, elapsed,
            )
            if exc.code == 429:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                retry_at = _retry_after_datetime(retry_after)
                suffix = f" Retry-After: {retry_after}." if retry_after else ""
                raise SamGovRateLimitError(
                    f"SAM.gov rate limit reached.{suffix}", retry_at=retry_at
                ) from exc
            if exc.code in {500, 502, 503, 504} and attempt == 0:
                time.sleep(1)
                continue
            raise SamGovError(f"SAM.gov returned HTTP {exc.code}.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            logger.warning(
                "sam_request_network_error offset=%s error_type=%s attempt=%s elapsed_ms=%s",
                offset, type(exc).__name__, attempt + 1, elapsed,
            )
            if attempt == 0:
                time.sleep(1)
                continue
            raise SamGovError(f"SAM.gov request failed ({type(exc).__name__}).") from exc
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        logger.warning("sam_response_invalid_json offset=%s bytes=%s", offset, len(body))
        raise SamGovError("SAM.gov returned invalid JSON.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("opportunitiesData", []), list):
        raise SamGovError("SAM.gov response has an unexpected structure.")
    if "totalRecords" not in data:
        raise SamGovError("SAM.gov response is missing totalRecords.")
    logger.info(
        "sam_response_parsed offset=%s records=%s total_records=%s",
        offset, len(data.get("opportunitiesData") or []), data.get("totalRecords"),
    )
    return data


def _next_utc_time(hour):
    now = timezone.now()
    at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return at if at > now else at + timedelta(days=1)


def _next_poll_after(completed):
    """One fresh sweep a day at 00:00 UTC, when the request allowance resets.

    A large sweep needs the whole allowance, so a later start would be skipped
    whenever any request had already been used that day. Unfinished sweeps
    continue soon.
    """
    return _next_utc_time(0) if completed else timezone.now() + timedelta(minutes=5)


def ingest_opportunities(posted_from: date, posted_to: date, *, api_key=None, limit=250, max_pages=1, max_seconds=240, opener=urlopen, sleep=time.sleep, resume=True):
    """Fetch a bounded window; max_pages is deliberate protection for limited daily API quotas."""
    api_key = api_key or os.environ.get("SAM_API_KEY")
    if not api_key:
        raise SamGovError("SAM_API_KEY is not configured.")
    if posted_from > posted_to:
        raise ValueError("posted_from must be on or before posted_to.")
    if (posted_to - posted_from).days > 365:
        raise ValueError("SAM.gov posted date windows cannot exceed one year.")
    if not 1 <= limit <= 1000 or max_pages < 1:
        raise ValueError("limit must be 1-1000 and max_pages must be positive.")
    if not 30 <= max_seconds <= 300:
        raise ValueError("max_seconds must be between 30 and 300.")

    state, _ = PollingState.objects.get_or_create(feed_key=FEED_KEY)
    with transaction.atomic():
        state = PollingState.objects.select_for_update().get(pk=state.pk)
        lease_now = timezone.now()
        if state.lease_expires_at and state.lease_expires_at > lease_now:
            raise SamGovError("A SAM.gov ingestion cycle is already running.")
        same_window = (
            resume
            and state.window_posted_from == posted_from
            and state.window_posted_to == posted_to
        )
        if same_window and state.next_offset and state.window_page_size is None:
            # Legacy offsets counted records, while the current API contract uses
            # zero-based page indexes. Their meaning cannot be converted safely:
            # replay this date window from page 0 so no notices are silently skipped.
            state.next_offset = 0
            state.window_page_size = limit
            state.initial_backfill_complete = False
            state.catchup_required = False
            state.save(update_fields=[
                "next_offset", "window_page_size",
                "initial_backfill_complete", "catchup_required", "updated_at",
            ])
        if same_window and state.window_page_size is not None and state.window_page_size != limit:
            saved_page_size = state.window_page_size
            if saved_page_size < 1:
                raise SamGovError("The saved SAM.gov page size is invalid; refusing to resume.")
            # Preserve the count of records already covered by the old cursor.
            # Floor division deliberately replays any overlapping records rather
            # than skipping records when the new page size does not divide evenly.
            state.next_offset = (state.next_offset * saved_page_size) // limit
            state.window_page_size = limit
            state.save(update_fields=[
                "next_offset", "window_page_size", "updated_at",
            ])
        # Recover hard-killed workers; the command budget is at most five minutes.
        stale_before = lease_now - timedelta(minutes=30)
        IngestionRun.objects.filter(feed_key=FEED_KEY, status=IngestionRun.Status.RUNNING, started_at__lt=stale_before).update(
            status=IngestionRun.Status.PARTIAL, completed_at=lease_now,
            error_detail="Recovered stale run after its worker stopped before finalizing.",
        )
        state.last_attempt_at = lease_now
        state.lease_expires_at = lease_now + timedelta(minutes=30)
        state.save(update_fields=["last_attempt_at", "lease_expires_at", "updated_at"])

    if same_window:
        offset = state.next_offset
        state.window_page_size = limit
        state.save(update_fields=["window_page_size", "updated_at"])
    else:
        offset = 0
        state.window_posted_from = posted_from
        state.window_posted_to = posted_to
        state.next_offset = 0
        state.window_page_size = limit
        state.save(update_fields=[
            "window_posted_from", "window_posted_to", "next_offset",
            "window_page_size", "updated_at",
        ])

    run = IngestionRun.objects.create(posted_from=posted_from, posted_to=posted_to)

    seen_ids = set()
    total = 0
    deadline = time.monotonic() + max_seconds
    try:
        for page_index in range(max_pages):
            if time.monotonic() >= deadline:
                logger.info("sam_time_budget_reached next_offset=%s", offset)
                break
            logger.info("sam_page_start page=%s offset=%s", page_index + 1, offset)
            data = _fetch_page(api_key, posted_from, posted_to, offset, limit, opener=opener)
            run.pages_fetched += 1
            total = int(data.get("totalRecords") or 0)
            run.total_records_reported = total
            records = data.get("opportunitiesData") or []
            if not records:
                break
            processed_count = 0
            skipped = 0
            # A fetched page is always finished: it already cost a request, and
            # abandoning it would repeat the same page forever.
            for record_index, payload in enumerate(records, start=1):
                notice_id = str(payload.get("noticeId") or "").strip() if isinstance(payload, dict) else ""
                if not notice_id or len(notice_id) > 64:
                    skipped += 1
                    logger.warning("sam_record_skipped reason=no_usable_id offset=%s record=%s", offset, record_index)
                    continue
                if notice_id in seen_ids:
                    processed_count += 1
                    continue
                seen_ids.add(notice_id)
                record_started = time.monotonic()
                try:
                    _, created = upsert_sam_notice(payload)
                except (ValueError, TypeError, AttributeError, DataError):
                    skipped += 1
                    logger.exception("sam_record_skipped notice_id=%s", notice_id)
                    continue
                if created:
                    run.notices_created += 1
                else:
                    run.notices_updated += 1
                processed_count += 1
                run.records_seen += 1
                if record_index % 5 == 0:
                    logger.info(
                        "sam_page_progress page_offset=%s processed=%s page_records=%s "
                        "last_record_ms=%s elapsed_ms=%s",
                        offset, processed_count, len(records),
                        int((time.monotonic() - record_started) * 1000),
                        int((time.monotonic() - (deadline - max_seconds)) * 1000),
                    )
            if skipped:
                run.error_detail += f"Skipped {skipped} unusable record(s) on page {offset}. "
            # GSA defines offset as a zero-based page index. Advance one
            # page regardless of the number of records returned.
            offset += 1
            state.next_offset = offset
            state.save(update_fields=["next_offset", "updated_at"])
            if offset * limit >= total:
                break
            if page_index + 1 < max_pages:
                sleep(0.2)

        completed = total == 0 or offset * limit >= total or not records
        run.status = IngestionRun.Status.SUCCEEDED if completed else IngestionRun.Status.PARTIAL
        run.completed_at = timezone.now()
        run.save()
        logger.info("sam_ingestion_result status=%s pages=%s records=%s next_offset=%s total=%s", run.status, run.pages_fetched, run.records_seen, offset, total)
        if completed:
            window_days = (posted_to - posted_from).days
            if window_days >= 89 and not state.initial_backfill_complete:
                state.initial_backfill_complete = True
                state.catchup_required = True
            elif window_days >= 89 and state.initial_backfill_complete and state.catchup_required:
                state.catchup_required = False
            state.window_posted_from = None
            state.window_posted_to = None
            state.next_offset = 0
            state.window_page_size = None
        if completed:
            state.last_success_at = timezone.now()
            state.failure_count = 0
            state.last_error = ""
        state.next_poll_at = _next_poll_after(completed)
        state.lease_expires_at = None
        state.save(update_fields=[
            "last_success_at", "failure_count", "last_error", "next_poll_at",
            "lease_expires_at", "window_posted_from", "window_posted_to",
            "next_offset", "window_page_size", "initial_backfill_complete", "catchup_required", "updated_at",
        ])
        return run
    except SamGovBudgetError as exc:
        run.status = IngestionRun.Status.PARTIAL
        run.error_detail = str(exc)
        run.completed_at = timezone.now()
        run.save()
        state.lease_expires_at = None
        state.next_poll_at = _next_utc_time(0)
        state.save(update_fields=["lease_expires_at", "next_poll_at", "updated_at"])
        return run
    except Exception as exc:
        run.status = IngestionRun.Status.FAILED if run.records_seen == 0 else IngestionRun.Status.PARTIAL
        run.error_detail = str(exc)[:4000]
        run.completed_at = timezone.now()
        run.save()
        state.failure_count += 1
        state.last_error = str(exc)[:4000]
        state.lease_expires_at = None
        if isinstance(exc, SamGovRateLimitError):
            state.next_poll_at = exc.retry_at
        else:
            # Every attempt costs a request, so do not retry in a tight loop.
            state.next_poll_at = timezone.now() + timedelta(hours=2)
        state.save(update_fields=[
            "failure_count", "last_error", "lease_expires_at", "next_poll_at", "updated_at"
        ])
        raise
