"""Read-only detached price history and legal two-family triage.

Only a trusted service can supply the property observations and evidence.
Never infer detached status from a listing category or rental legality from rent.
"""

from datetime import date
from typing import Literal

from pydantic import Field

from app.engine.affordability import calculate_affordability
from app.engine.house_hack import ClosedModel, TwoFamily
from app.engine.property_matcher import analyze_property
from app.routes.product_models import FinancialProfile, PropertyListing, SearchCriteria


class PricePoint(ClosedModel):
    observed: date
    price_usd: float = Field(gt=0, le=50_000_000)


class DetachedHistory(ClosedModel):
    prices: list[PricePoint] = Field(min_length=1, max_length=12)
    change_usd: float | None
    monthly_cost_usd: float | None
    cash_required_usd: float
    fits_budget: bool | None
    active_confirmed: Literal[False] = False
    unresolved: list[Literal["dues"]] = Field(max_length=1)


def detached_history(
    listing: PropertyListing, profile: FinancialProfile, observed: date, prior: list[PricePoint], *,
    detached: bool | None, detached_record: str | None,
) -> DetachedHistory | None:
    if (detached is not True or not (detached_record or "").strip()
            or listing.property_type.casefold() != "single family"):
        return None
    if len(prior) > 11 or any(point.observed >= observed for point in prior):
        raise ValueError("Use at most eleven earlier observations")
    if len({point.observed for point in prior}) != len(prior):
        raise ValueError("Use one observation per date")
    points = sorted(prior, key=lambda point: point.observed)
    points.append(PricePoint(observed=observed, price_usd=listing.price))
    # The source must explicitly verify even zero dues.
    if listing.hoa_source != "verified":
        listing = listing.model_copy(update={"hoa_monthly": None})
    budget = calculate_affordability(profile).primary
    metrics = analyze_property(listing, SearchCriteria(purpose="primary"), profile).metrics
    cost = metrics.total_monthly_housing_cost
    return DetachedHistory(
        prices=points,
        change_usd=round(listing.price - points[0].price_usd, 2) if prior else None,
        monthly_cost_usd=cost, cash_required_usd=metrics.cash_required,
        fits_budget=(cost <= budget.monthly_payment_budget and metrics.cash_required <= budget.capital_available)
                    if cost is not None else None,
        unresolved=[] if cost is not None else ["dues"],
    )


class Pending(ClosedModel):
    reference: str = Field(pattern=r"^[a-z0-9-]{1,36}$")
    missing: list[Literal["legal two-unit record", "owner unit rent evidence", "tenant unit rent evidence"]]


def separate_two_family(deals: dict[str, TwoFamily]) -> tuple[dict[str, TwoFamily], list[Pending], int]:
    if len(deals) > 20:
        raise ValueError("Review at most twenty opportunities per batch")
    ready, review, excluded = {}, [], 0
    for reference, deal in deals.items():
        if deal.legal_status == "ineligible":
            excluded += 1
        elif deal.missing:
            review.append(Pending(reference=reference, missing=deal.missing))
        else:
            ready[reference] = deal
    return ready, review, excluded
