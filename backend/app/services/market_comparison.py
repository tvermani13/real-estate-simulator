"""Bounded, round-robin city screening. No saved searches, rental lookups or email."""

import asyncio
import math
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.engine.property_matcher import analyze_property
from app.routes.product_models import FinancialProfile, PropertyListing, PropertyMatch, SearchCriteria
from app.services.property_providers import PropertyProvider, PropertyProviderError, ProviderQuotaError


class Coverage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    market: str
    status: Literal["complete", "truncated", "unavailable", "timeout", "quota"] = "truncated"
    requests: int = 0
    fetched: int = 0
    invalid: int = 0
    duplicates: int = 0
    outside_filters: int = 0
    above_fee_limit: int = 0
    missing_dues: int = 0
    with_dues: int = 0


@dataclass
class MarketResults:
    mode: str
    coverage: list[Coverage]
    candidates: list[PropertyMatch] = field(default_factory=list)
    missing: list[PropertyMatch] = field(default_factory=list)

    @property
    def partial(self) -> bool:
        return any(c.status != "complete" or c.invalid for c in self.coverage)


async def compare_markets(
    provider: PropertyProvider, profile: FinancialProfile, cities: list[str], *,
    max_price: float = 450_000, max_dues: float = 400, min_bedrooms: int = 2,
    max_requests: int = 8, seconds: float = 45, page_size: int = 24,
) -> MarketResults:
    # One request per page. Only primary residences, since investment scans also require rental comps.
    if (not 1 <= len(cities) <= 4 or len({m.strip().casefold() for m in cities}) != len(cities)
            or any(not 2 <= len(m.strip()) <= 80 for m in cities)
            or not 1 <= max_requests <= 8 or not 1 <= page_size <= 24 or not 0 < seconds <= 60
            or not 0 < max_price <= 10_000_000 or not 0 <= max_dues <= 20_000):
        raise ValueError("Invalid market or budget")
    criteria = [SearchCriteria(
        location=m.strip(), purpose="primary", max_price=max_price, min_bedrooms=min_bedrooms,
        property_types=["Condo"], max_days_on_market=None,
    ) for m in cities]
    result = MarketResults(provider.mode, [Coverage(market=c.location) for c in criteria])
    queue = list(zip(criteria, result.coverage))
    deadline = asyncio.get_running_loop().time() + seconds
    seen_ids: set[tuple[str, str]] = set()
    seen_addresses: set[str] = set()
    for _ in range(max_requests):
        if not queue:
            break
        query, stats = queue.pop(0)
        if asyncio.get_running_loop().time() >= deadline:
            stats.status = "timeout"
            for _, remaining in queue:
                remaining.status = "timeout"
            break
        try:
            stats.requests += 1
            async with asyncio.timeout_at(deadline):
                page = await provider.sale_page(query, offset=stats.fetched, limit=page_size)
        except ProviderQuotaError:
            stats.status = "quota"
            for _, remaining in queue:
                remaining.status = "quota"
            break
        except PropertyProviderError:
            stats.status = "unavailable"
            continue
        except TimeoutError:
            stats.status = "timeout"
            continue
        stats.fetched += page.received
        stats.invalid += page.received - len(page.listings)
        if page.more:
            queue.append((query, stats))
        else:
            stats.status = "complete"
        for item in page.listings:
            if not valid_listing(item):
                stats.invalid += 1
                continue
            if (item.property_type.casefold() != "condo" or item.price > max_price
                    or item.bedrooms < min_bedrooms or item.bathrooms < query.min_bathrooms
                    or f"{item.city}, {item.state}".casefold() != query.location.casefold()):
                stats.outside_filters += 1
                continue
            address = " ".join(f"{item.address} {item.city} {item.state}".casefold().split())
            identity = (item.provider, item.id)
            if identity in seen_ids or address in seen_addresses:
                stats.duplicates += 1
                continue
            seen_ids.add(identity)
            seen_addresses.add(address)
            if item.hoa_monthly is None:
                stats.missing_dues += 1
                result.missing.append(analyze_property(item, query, profile))
            elif item.hoa_monthly > max_dues:
                stats.above_fee_limit += 1
            else:
                # Reported values are a screen only. Verification is a separate decision.
                stats.with_dues += 1
                result.candidates.append(analyze_property(item, query, profile))
    result.candidates.sort(key=lambda match: (
        match.metrics.total_monthly_housing_cost, match.listing.price, match.listing.id,
    ))
    result.missing.sort(key=lambda match: (match.listing.price, match.listing.id))
    return result


def valid_listing(item: PropertyListing) -> bool:
    return bool(item.id.strip() and item.address.strip() and item.price > 0 and all(
        math.isfinite(v) and v >= 0 for v in (item.price, item.bedrooms, item.bathrooms)
    ))
