"""Fixed examples only. No provider factory, account lookups or saved-search actions."""

from app.engine.affordability import calculate_affordability
from app.mcp.contracts import Affordability, Condo, Preview, Status
from app.routes.product_models import FinancialProfile, SearchCriteria
from app.services.property_providers import DemoPropertyProvider
from app.services.property_scan import preview_scan


def example_profile() -> FinancialProfile:
    # The product model's illustrative defaults with an explicit condo fee assumption.
    return FinancialProfile(primary_hoa_monthly=315)


async def status() -> Status:
    return Status(
        profile_source="synthetic", provider_mode="demo", personalized_access=False, profile_as_of=None
    )


async def affordability() -> Affordability:
    profile = example_profile()
    primary = calculate_affordability(profile).primary
    return Affordability(
        profile_source="synthetic",
        provider_mode="demo",
        purpose="primary",
        comfortable_min_usd=primary.comfortable_min,
        comfortable_max_usd=primary.comfortable_max,
        stretch_max_usd=primary.stretch_max,
        monthly_budget_usd=primary.monthly_payment_budget,
        mortgage_rate=profile.mortgage_rate,
        term_years=profile.mortgage_term_years,
        down_payment_fraction=primary.down_payment_pct,
        assumed_monthly_hoa_usd=profile.primary_hoa_monthly,
    )


async def preview() -> Preview:
    criteria = SearchCriteria(
        location="Stamford, CT", property_types=["Condo"], min_bedrooms=2, max_price=450_000
    )
    matches = await preview_scan(criteria, example_profile(), DemoPropertyProvider())
    return Preview(
        profile_source="synthetic",
        provider_mode="demo",
        market=criteria.location,
        condos=[
            Condo(
                bedrooms=match.listing.bedrooms,
                price_usd=match.listing.price,
                assumed_monthly_hoa_usd=match.listing.hoa_monthly,
                monthly_housing_cost_usd=match.metrics.total_monthly_housing_cost,
                cash_required_usd=match.metrics.cash_required,
                score=match.score,
            )
            for match in matches[:5]
        ],
    )
