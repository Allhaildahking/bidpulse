"""Database-side grouping of matched SAM.gov notices into opportunities."""
from django.db.models import Case, F, Value, When, Window
from django.db.models.functions import Lower, Trim, Concat
from django.db.models.functions.window import RowNumber


def latest_opportunity_queryset(matches):
    """Return one deterministic representative notice per profile/opportunity.

    SAM.gov's public search feed does not document a source modification timestamp.
    Prefer the source timestamp if a future/alternate source supplies one, then the
    posted date. Stable notice-id and row-id tie-breakers prevent polling order from
    changing the representative when source timestamps are unavailable.
    """
    matches = matches.annotate(
        _agency_key=Lower(Trim("notice__agency_name")),
        _solicitation_key=Lower(Trim("notice__solicitation_number")),
    ).annotate(
        _opportunity_key=Case(
            When(
                _agency_key="",
                then=Concat(Value("notice:"), F("notice__sam_notice_id")),
            ),
            When(
                _solicitation_key="",
                then=Concat(Value("notice:"), F("notice__sam_notice_id")),
            ),
            default=Concat(
                F("_agency_key"), Value("::"), F("_solicitation_key")
            ),
        )
    ).annotate(
        _opportunity_rank=Window(
            expression=RowNumber(),
            partition_by=[F("profile_id"), F("_opportunity_key")],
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
