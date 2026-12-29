"""Database-side ordering of matched SAM.gov notices.

SAM.gov noticeId is the only stable identity guaranteed by the ingested API
and daily-file records. Solicitation number plus agency text is not a safe
opportunity key: solicitation numbers can be reused and agency labels can
differ between feeds. Until a documented parent/related-notice identifier is
ingested, keep distinct notice IDs distinct rather than silently merging them.
"""
from datetime import date

from django.db.models import F
from django.utils import timezone


def _listing_key(match):
    """Same client, solicitation number and title; blank numbers never group."""
    number = match.notice.solicitation_number.strip().upper()
    if not number:
        return (match.pk,)
    return (match.profile_id, number, " ".join(match.notice.title.casefold().split()))


def _newest_first(match):
    notice = match.notice
    deadline = notice.response_deadline
    # Same posting day: lead with the earlier deadline, the safer one to show.
    return (
        -(notice.posted_date or date.min).toordinal(),
        deadline.timestamp() if deadline else float("inf"),
        -notice.pk,
    )


def group_listings(matches):
    """Show repeat postings of one opportunity once, without hiding any.

    Returns one match per listing, in the order the listings first appear. It is
    the most recently posted one; the rest are on its ``others`` attribute so
    every notice and deadline stays visible. ``soonest`` is the notice with the
    nearest open deadline, which decides how urgent the listing is. Nothing is
    changed in the database.
    """
    groups = {}
    for match in matches:
        groups.setdefault(_listing_key(match), []).append(match)
    now = timezone.now()
    result = []
    for members in groups.values():
        lead, *others = sorted(members, key=_newest_first)
        lead.others = others
        lead.soonest = min(
            (m.notice for m in (lead, *others)
             if m.notice.response_deadline and m.notice.response_deadline > now),
            key=lambda notice: notice.response_deadline,
            default=lead.notice,
        )
        result.append(lead)
    return result


def ordered_notice_matches_queryset(matches):
    """Return every distinct SAM.gov notice, ordered newest posted first.

    The unique Notice.sam_notice_id already collapses repeated observations of
    the same notice. We deliberately do not infer amendment relationships from
    solicitation number or agency display text.
    """
    return matches.order_by(
        F("notice__posted_date").desc(nulls_last=True),
        "notice__sam_notice_id",
        "pk",
    )
