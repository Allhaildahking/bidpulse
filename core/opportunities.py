"""Presentation helpers for grouping SAM.gov notices into opportunities."""
import unicodedata
from datetime import date


def _normalized(value):
    value = unicodedata.normalize("NFKC", value or "")
    return " ".join(value.split()).casefold()


def _identity(match):
    notice = match.notice
    solicitation = _normalized(notice.solicitation_number)
    agency = _normalized(notice.agency_name)
    if solicitation and agency:
        return (match.profile_id, agency, solicitation)
    return (match.profile_id, "notice", _normalized(notice.sam_notice_id))


def _recency(match):
    notice = match.notice
    return (
        notice.posted_date or date.min,
        notice.source_updated_at or notice.updated_at,
        notice.pk,
    )


def latest_opportunity_matches(matches):
    """Return the newest notice per profile/agency/solicitation, retaining stored history."""
    newest = {}
    for match in matches:
        key = _identity(match)
        current = newest.get(key)
        if current is None or _recency(match) > _recency(current):
            newest[key] = match
    return sorted(newest.values(), key=_recency, reverse=True)
