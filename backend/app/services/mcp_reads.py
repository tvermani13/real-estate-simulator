"""Backend-only read projections. No HTTP route, MCP registration or live provider.

Use with an injected read-only connection and a verified grant. The standalone
adapter image must never carry this module, the DB driver wiring or a data mount.
"""

import logging
import sqlite3
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, TypeAdapter

from app.core.database import json_loads
from app.engine.affordability import calculate_affordability
from app.engine.property_matcher import analyze_property
from app.mcp.authorization import BUDGET, PERMISSIONS, Denied, GrantAuthority
from app.routes.product_models import PropertyMatch, SearchCriteria
from app.services.profile_provenance import PRIMARY_INPUTS, _read
from app.services.property_providers import DemoPropertyProvider
from app.services.property_scan import preview_scan

audit = logging.getLogger("hearthline.reads")
timestamp = TypeAdapter(AwareDatetime)


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Status(Closed):
    provider_mode: Literal["demo"] = "demo"
    profile: Literal["missing", "unconfirmed", "ready"]
    profile_source: Literal["missing", "unconfirmed", "manual", "synced", "mixed"]
    manual_overrides: bool
    oldest_input_recorded_at: AwareDatetime | None
    # Confirmation timestamps cannot establish the age of upstream bank data.
    upstream_as_of: AwareDatetime | None = None


class Missing(Closed):
    reason: Literal["missing_profile", "unconfirmed_profile"]


class Budget(Closed):
    comfortable_min_usd: float
    comfortable_max_usd: float
    stretch_max_usd: float
    monthly_budget_usd: float
    mortgage_rate: float
    term_years: int
    down_payment_fraction: float
    assumed_monthly_hoa_usd: float


class Search(Closed):
    search_id: UUID
    last_scanned_at: AwareDatetime | None


class Searches(Closed):
    items: list[Search] = Field(max_length=20)
    truncated: bool


class Listing(Closed):
    match_id: UUID | None
    last_seen_at: AwareDatetime | None
    active_confirmed: Literal[False] = False
    price_usd: float = Field(gt=0)
    bedrooms: float = Field(ge=0)
    dues_usd: float | None
    dues_source: Literal["unknown", "demo", "reported", "verified"]
    monthly_cost_usd: float | None
    cash_required_usd: float | None


class Listings(Closed):
    source: Literal["historical", "demo"]
    items: list[Listing] = Field(max_length=10)
    truncated: bool


class ResourceUnavailable(Exception):
    """Missing, guessed and other people's identifiers have the same outcome."""


def _key(value: str) -> str:
    try:
        return str(UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ResourceUnavailable from None


def _listing(match: PropertyMatch, *, key=None, seen=None, derived=False) -> Listing:
    item = match.listing
    # Legacy zeroes have no supporting evidence. Ignore their cached totals.
    known = item.hoa_monthly is not None and item.hoa_source != "unknown"
    return Listing(
        match_id=key, last_seen_at=seen, bedrooms=item.bedrooms, price_usd=item.price,
        dues_usd=item.hoa_monthly if known else None,
        dues_source=item.hoa_source if known else "unknown",
        monthly_cost_usd=match.metrics.total_monthly_housing_cost if derived and known else None,
        cash_required_usd=match.metrics.cash_required if derived else None,
    )


def read_scopes(name: str) -> frozenset[str]:
    # The static market status contains no profile. The backend status does.
    if name not in PERMISSIONS:
        raise Denied
    return frozenset(PERMISSIONS[name] | ({BUDGET} if name == "hearthline_get_status" else set()))


class ScopedReads:
    def __init__(self, authority: GrantAuthority, db: sqlite3.Connection):
        if not db.execute("PRAGMA query_only").fetchone()[0]:
            raise ValueError("Read-only database required")
        self.auth = authority
        self.db = db

    async def call(self, token: str, operation: str, *, resource_id: str | None = None):
        owner = self.auth.authorize(token, operation, required=read_scopes(operation))
        has_id = operation in {"hearthline_get_matches", "hearthline_analyze_property"}
        if has_id != (resource_id is not None):
            raise ResourceUnavailable
        key = _key(resource_id) if has_id else None
        try:
            result = await self._read(owner, operation, key)
            # A grant can expire or be withdrawn while a provider is responding.
            if self.auth.authorize(token) != owner:
                raise Denied
        except (Denied, ResourceUnavailable):
            audit.info("Read denied for %s", operation)
            raise
        except Exception:
            audit.warning("Read failed for %s", operation)
            raise ResourceUnavailable from None
        audit.info("Read completed for %s", operation)
        return result

    async def _read(self, owner, operation, key):
        where, params = owner.match("s")
        if operation == "hearthline_list_searches":
            rows = self.db.execute(
                f"SELECT id, last_scanned_at FROM saved_searches s WHERE {where} "
                "ORDER BY updated_at DESC, id LIMIT 21", params,
            ).fetchall()
            return Searches(items=[Search(search_id=r[0], last_scanned_at=r[1]) for r in rows[:20]],
                            truncated=len(rows) > 20)

        if operation == "hearthline_get_matches":
            # A left join distinguishes an owned empty search from an inaccessible one.
            rows = self.db.execute(
                "SELECT m.id, m.match_json, m.last_seen_at FROM saved_searches s "
                "LEFT JOIN listing_matches m ON m.search_id=s.id "
                f"WHERE {where} AND s.id=? ORDER BY m.last_seen_at DESC, m.id LIMIT 11",
                (*params, key),
            ).fetchall()
            if not rows:
                raise ResourceUnavailable
            return Listings(source="historical", truncated=len(rows) > 10, items=[
                _listing(PropertyMatch.model_validate(json_loads(r[1])), key=r[0], seen=timestamp.validate_python(r[2]))
                for r in rows[:10] if r[0] is not None
            ])

        if operation not in {"hearthline_get_status", "hearthline_get_affordability",
                             "hearthline_preview_scan", "hearthline_analyze_property"}:
            raise Denied
        if operation == "hearthline_analyze_property":
            row = self.db.execute(
                "SELECT m.match_json, m.last_seen_at FROM listing_matches m "
                f"JOIN saved_searches s ON s.id=m.search_id WHERE {where} AND m.id=?",
                (*params, key),
            ).fetchone()
            if not row:
                raise ResourceUnavailable

        record = _read(self.db, owner)
        profile = record.for_analysis()
        if operation == "hearthline_get_status":
            state = "ready" if profile else ("unconfirmed" if record.saved else "missing")
            origins = {record.origins[k].source for k in PRIMARY_INPUTS} if profile else set()
            source = state
            if profile:
                source = "manual" if "synced" not in origins else ("synced" if origins == {"synced"} else "mixed")
            return Status(
                profile=state, profile_source=source, manual_overrides="override" in origins,
                upstream_as_of=record.oldest_import if profile else None,
                oldest_input_recorded_at=min(record.origins[k].at for k in PRIMARY_INPUTS) if profile else None,
            )
        if profile is None:
            return Missing(reason="unconfirmed_profile" if record.saved else "missing_profile")
        if operation == "hearthline_get_affordability":
            primary = calculate_affordability(profile).primary
            return Budget(
                comfortable_min_usd=primary.comfortable_min, comfortable_max_usd=primary.comfortable_max,
                stretch_max_usd=primary.stretch_max, monthly_budget_usd=primary.monthly_payment_budget,
                mortgage_rate=profile.mortgage_rate, term_years=profile.mortgage_term_years,
                down_payment_fraction=primary.down_payment_pct, assumed_monthly_hoa_usd=profile.primary_hoa_monthly,
            )

        criteria = SearchCriteria(location="Stamford, CT", purpose="primary", property_types=["Condo"],
                                  min_bedrooms=2, max_price=450_000)
        if operation == "hearthline_preview_scan":
            matches = await preview_scan(criteria, profile, DemoPropertyProvider())
            return Listings(source="demo", truncated=len(matches) > 10,
                            items=[_listing(m, derived=True) for m in matches[:10]])
        listing = PropertyMatch.model_validate(json_loads(row[0])).listing
        if listing.hoa_source == "unknown":
            listing.hoa_monthly = None
        analysis = analyze_property(listing, criteria, profile)
        return Listings(source="historical", truncated=False, items=[
            _listing(analysis, key=key, seen=timestamp.validate_python(row[1]), derived=True),
        ])
