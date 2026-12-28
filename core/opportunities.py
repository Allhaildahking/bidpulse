"""Database-side grouping of matched SAM.gov notices into opportunities."""
from django.db.models import Case, F, Value, When, Window
from django.db.models.functions import Lower, Trim
from django.db.models.functions.window import RowNumber


def latest_opportunity_queryset(matches):
    """Return one deterministic representative notice per profile/opportunity.

    The public SAM.gov search feed does not document a source modification
    timestamp. Prefer it if a future/alternate source supplies one, then posted
    date. Stable notice-ID and row-ID tie-breakers prevent polling order from
    changing the representative when source timestamps are unavailable.
    """
    matches = matches.annotate(
        _agency_key=Lower(Trim("notice__agency_name")),
        _solicitation_key=Lower(Trim("notice__solicitation_number")),
    ).annotate(
        _identity_agency=Case(
            When(_agency_key="", then=Value("")),
            default=F("_agency_key"),
        ),
        _identity_solicitation=Case(
            When(_agency_key="", then=Value("")),
            When(_solicitation_key="", then=Value("")),
            default=F("_solicitation_key"),
        ),
        _identity_notice=Case(
            When(_agency_key="", then=F("notice__sam_notice_id")),
            When(_solicitation_key="", then=F("notice__sam_notice_id")),
            default=Value(""),
        ),
    ).annotate(
        _opportunity_rank=Window(
            expression=RowNumber(),
            partition_by=[
                F("profile_id"),
                F("_identity_agency"),
                F("_identity_solicitation"),
                F("_identity_notice"),
            ],
            order_by=[
                F("notice__posted_date").desc(nulls_last=True),
                F("notice__source_updated_at").desc(nulls_last=True),
                F("notice__sam_notice_id").asc(),
                F("pk").asc(),
            ],
        )
    )
    return matches.filter(_opportunity_rank=1).order_by(
        F("notice__posted_date").desc(nulls_last=True),
        F("notice__source_updated_at").desc(nulls_last=True),
        "notice__sam_notice_id",
        "pk",
    )
