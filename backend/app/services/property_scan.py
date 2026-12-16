"""Listing discovery shared by explicit previews and the saved-search workflow."""

from app.engine.affordability import calculate_affordability
from app.engine.property_matcher import analyze_property
from app.routes.product_models import FinancialProfile, PropertyMatch, SearchCriteria
from app.services.property_providers import PropertyProvider


async def preview_scan(
    criteria: SearchCriteria, profile: FinancialProfile, provider: PropertyProvider
) -> list[PropertyMatch]:
    """Fetch and rank only. The caller owns provider selection and any persistence."""
    if criteria.max_price is None:
        ranges = calculate_affordability(profile)
        budget = ranges.primary if criteria.purpose == "primary" else ranges.investment
        criteria = criteria.model_copy(update={"max_price": budget.comfortable_max})

    listings = await provider.sale_listings(criteria)
    matches = [analyze_property(listing, criteria, profile) for listing in listings]
    return sorted(matches, key=lambda match: match.score, reverse=True)
