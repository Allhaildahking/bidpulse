"""Database-side ordering of matched SAM.gov notices.

SAM.gov noticeId is the only stable identity guaranteed by the ingested API
and daily-file records. Solicitation number plus agency text is not a safe
opportunity key: solicitation numbers can be reused and agency labels can
differ between feeds. Until a documented parent/related-notice identifier is
ingested, keep distinct notice IDs distinct rather than silently merging them.
"""
from django.db.models import F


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
