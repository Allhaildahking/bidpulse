"""Source-independent notice rules shared by the SAM.gov API and daily file."""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone as dt_timezone

from django.utils.dateparse import parse_date, parse_datetime

COMBINED = "Combined Synopsis/Solicitation"
SUPPORTED_TYPES = {"solicitation", "presolicitation", COMBINED.casefold()}

# A source time with no timezone could be anywhere on earth.
LATEST_ZONE = dt_timezone(timedelta(hours=-12))    # expiry: never hide a notice early
EARLIEST_ZONE = dt_timezone(timedelta(hours=14))   # urgent: never warn too late


@dataclass(frozen=True)
class Deadline:
    text: str = ""
    expires: datetime | None = None
    urgent: datetime | None = None
    invalid: bool = False


def parse_deadline(value):
    text = str(value or "").strip()
    if not text:
        return Deadline()
    raw = text.replace("Z", "+00:00")
    try:
        if len(raw) == 10:
            parsed = datetime.combine(parse_date(raw), time(23, 59, 59))
        else:
            parsed = parse_datetime(raw)
        if parsed is None:
            parsed = datetime.combine(datetime.strptime(raw, "%m/%d/%Y").date(), time(23, 59, 59))
        if parsed.tzinfo is not None:
            return Deadline(text[:64], parsed, parsed)
        return Deadline(
            text[:64],
            parsed.replace(tzinfo=LATEST_ZONE),
            parsed.replace(tzinfo=EARLIEST_ZONE),
        )
    except (TypeError, ValueError, OverflowError):
        return Deadline(text[:64], invalid=True)


def timezone_stated(text):
    tail = (text or "")[10:]
    return "Z" in tail or "+" in tail or "-" in tail


def canonical_type(value):
    raw = " ".join(str(value or "").split())
    lowered = raw.casefold()
    if lowered == COMBINED.casefold():
        return COMBINED
    if lowered in {"presolicitation", "pre-solicitation"}:
        return "Presolicitation"
    if lowered == "solicitation":
        return "Solicitation"
    return raw[:32]


def _squash(value):
    return " ".join(str(value or "").split())


# Optional fields are only compared when both sides have them, so a source that
# omits one does not look like an amendment.
OPTIONAL = ("solicitation_number", "naics_code", "set_aside_code")


def material(values):
    deadline = values.get("response_deadline")
    return {
        "title": _squash(values.get("title")),
        "notice_type": str(values.get("notice_type") or "").casefold(),
        "posted_date": str(values.get("posted_date") or ""),
        "response_deadline": deadline.astimezone(dt_timezone.utc).isoformat() if deadline else "",
        "is_active": bool(values.get("is_active")),
        "description": _squash(values.get("description")),
        **{key: _squash(values.get(key)).casefold() for key in OPTIONAL},
    }


def materially_changed(old, new):
    before, after = material(old), material(new)
    for key in before:
        if key in OPTIONAL or key == "description":
            if before[key] and after[key] and before[key] != after[key]:
                return True
        elif before[key] != after[key]:
            return True
    return False


def fingerprint(values):
    raw = json.dumps(material(values), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
