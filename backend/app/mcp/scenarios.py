"""A closed synthetic inventory for OAuth integration tests. No arbitrary financial or listing payloads."""

from dataclasses import replace
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.engine.acquisition_comparison import Comparison, CondoBenchmark, ProjectionAssumptions, compare
from app.engine.house_hack import Analysis, TwoFamily, Unit, underwrite
from app.engine.monte_carlo import margin_call_probability
from app.engine.property_matcher import analyze_property
from app.engine.sbloc_cashflow import compute_sbloc_cashflow
from app.engine.tax_drag import estimate_gross_sale_for_net_cash
from app.mcp.contracts import SyntheticResult
from app.mcp.tools import example_profile
from app.routes.product_models import PropertyListing, SearchCriteria
from app.services.house_watch import DetachedHistory, Pending, PricePoint, detached_history, separate_two_family
from app.services.market_comparison import Coverage, compare_markets
from app.services.property_providers import ListingPage, PropertyProvider
from app.services.transit import Evidence, Point, STATIONS, screen_condos

City = Literal["Stamford, CT", "Norwalk, CT", "Fairfield, CT", "Milford, CT"]
Listing = Literal["demo-1", "demo-2", "demo-3", "demo-4", "demo-5", "demo-6"]
DEMO = {"profile_source": "synthetic", "provider_mode": "demo"}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Screen(Closed):
    markets: list[City] = Field(default_factory=lambda: list(STATIONS), min_length=1, max_length=4)
    min_bedrooms: int = Field(default=2, ge=1, le=6)
    max_price: int = Field(default=450000, ge=100000, le=2000000)
    max_hoa_monthly: int = Field(default=400, ge=0, le=5000)
    max_station_walk_minutes: int = Field(default=15, ge=1, le=90)

    @model_validator(mode="after")
    def unique_markets(self):
        if len(set(self.markets)) != len(self.markets):
            raise ValueError("Use distinct markets")
        return self


class Selected(Closed):
    listing_id: Listing = "demo-1"


class ComparisonInput(Closed):
    listing_ids: list[Listing] = Field(default_factory=lambda: ["demo-1", "demo-2"], min_length=1, max_length=5)


class SearchInput(Closed):
    search_id: Literal["sample-condos"] = "sample-condos"


class ListingResult(Closed):
    listing_id: Listing
    market: City
    price: float
    bedrooms: float
    monthly_dues: float | None
    monthly_cost: float | None
    cash_required: float
    walk_minutes: int | None
    station: str
    unresolved: list[str]


class Selection(SyntheticResult):
    listings: list[ListingResult] = Field(max_length=5)


class Historical(Selection):
    last_seen_at: str
    active_confirmed: Literal[False]


class Searches(SyntheticResult):
    search_ids: list[Literal["sample-condos"]] = Field(max_length=1)


class Markets(SyntheticResult):
    coverage: list[Coverage] = Field(max_length=4)
    partial: bool
    excluded: int
    ranked: list[ListingResult] = Field(max_length=5)
    missing_dues: list[ListingResult] = Field(max_length=5)
    review: list[ListingResult] = Field(max_length=5)
    route_source: Literal["simulated"] = "simulated"


# Invented prices, dues and walking times. The missing-fee and luxury cases exercise review and exclusion.
SAMPLES = {
    "demo-1": ("Stamford, CT", 345000, 320, 13),
    "demo-2": ("Norwalk, CT", 310000, 285, 9),
    "demo-3": ("Fairfield, CT", 388000, 350, 11),
    "demo-4": ("Milford, CT", 298000, 390, 14),
    "demo-5": ("Norwalk, CT", 290000, None, 8),
    "demo-6": ("Stamford, CT", 419000, 300, 7),
}


def sample(identifier: str) -> PropertyListing:
    market, price, fee, _ = SAMPLES[identifier]
    station = STATIONS[market].stop
    return PropertyListing(
        id=identifier, provider="demo", address="Example " + identifier,
        city=market.split(",")[0], state="CT", property_type="Condo",
        price=price, bedrooms=2, bathrooms=1, hoa_monthly=fee, hoa_source="demo" if fee is not None else "unknown",
        latitude=station.latitude + int(identifier[-1]) / 1000, longitude=station.longitude,
    )


class Inventory(PropertyProvider):
    name = mode = "demo"

    async def sale_listings(self, criteria):
        return [sample(k) for k, row in SAMPLES.items() if row[0] == criteria.location]

    async def sale_page(self, criteria, *, offset, limit):
        all_rows = await self.sale_listings(criteria)
        rows = all_rows[offset:offset + limit]
        return ListingPage(rows, len(rows), offset + limit < len(all_rows))


class FixtureRouter:
    async def seconds(self, start: Point, end: Point) -> float | None:
        for key, (market, _, _, minutes) in SAMPLES.items():
            if start.latitude == sample(key).latitude and STATIONS[market].stop == end:
                return minutes * 60
        return None


def describe(match, minutes, unresolved) -> ListingResult:
    item = match.listing
    market = SAMPLES[item.id][0]
    return ListingResult(
        listing_id=item.id, market=market, price=item.price, bedrooms=item.bedrooms,
        monthly_dues=item.hoa_monthly, monthly_cost=match.metrics.total_monthly_housing_cost,
        cash_required=match.metrics.cash_required, walk_minutes=minutes, station=STATIONS[market].name,
        unresolved=list(unresolved),
    )


async def markets(args: Screen) -> Markets:
    result = await compare_markets(
        Inventory(), example_profile(), args.markets, max_price=args.max_price,
        max_dues=args.max_hoa_monthly, min_bedrooms=args.min_bedrooms,
    )
    stations = {k: replace(s, entrance=s.stop, entrance_evidence="fixture", service_evidence="fixture")
                for k, s in STATIONS.items()}
    facts = {("demo", k): Evidence(
        ownership="condo", luxury=k == "demo-6", flexible_subletting=True,
        ownership_record="fixture", leasing_record="fixture", dues_record="fixture",
        assessment_record="fixture", fee_inclusions="fixture", tax_record="fixture", luxury_record="fixture",
    ) for k in SAMPLES}
    screened = await screen_condos(
        result.candidates + result.missing, facts, FixtureRouter(), stations=stations,
        max_minutes=args.max_station_walk_minutes, max_dues=args.max_hoa_monthly, simulated=True,
    )
    def details(row):
        return describe(row.match, row.walk_minutes, row.unresolved)
    return Markets(
        **DEMO, coverage=result.coverage, partial=result.partial or screened.truncated,
        excluded=screened.excluded, ranked=[details(row) for row in screened.eligible[:5]],
        missing_dues=[details(row) for row in screened.review if "dues" in row.unresolved][:5],
        review=[details(row) for row in screened.review if "dues" not in row.unresolved][:5],
    )


async def properties(args: ComparisonInput) -> Selection:
    rows = []
    for key in dict.fromkeys(args.listing_ids):
        item = sample(key)
        match = analyze_property(item, SearchCriteria(location=SAMPLES[key][0]), example_profile())
        warnings = ["dues"] if item.hoa_monthly is None else []
        if key == "demo-6":
            warnings.append("luxury exclusion")
        rows.append(describe(match, SAMPLES[key][3], warnings))
    return Selection(**DEMO, listings=rows)


async def property_analysis(args: Selected) -> Selection:
    return await properties(ComparisonInput(listing_ids=[args.listing_id]))


async def searches(_: Closed) -> Searches:
    return Searches(**DEMO, search_ids=["sample-condos"])


async def history(_: SearchInput) -> Historical:
    sample_rows = await properties(ComparisonInput())
    return Historical(**DEMO, listings=sample_rows.listings, last_seen_at="2025-01-01T00:00:00Z", active_confirmed=False)


class HouseResult(SyntheticResult):
    analysis: Analysis
    assumed_unit_rents: list[float] = Field(min_length=2, max_length=2)
    assumed_price: float
    vacancy: float
    management: float
    mortgage_rate: float
    down_payment: float
    term_years: int
    evidence: Literal["simulated"] = "simulated"


class RankedCondo(ListingResult):
    extra_cash_vs_benchmark: float


class WatchExample(Closed):
    market: City
    evidence: Literal["simulated"] = "simulated"
    history: DetachedHistory


class AcquisitionResult(SyntheticResult):
    benchmark: ListingResult | None
    best_three: list[RankedCondo] = Field(max_length=3)
    two_family_review: list[Pending] = Field(max_length=5)
    detached_watchlist: list[WatchExample] = Field(max_length=4)
    route_source: Literal["simulated"] = "simulated"
    partial: bool
    house: HouseResult
    comparison: Comparison | None
    unresolved: list[str]


def two_family() -> TwoFamily:
    return TwoFamily(
        price=590000, legal_status="municipal_two_unit", legal_record="synthetic example only",
        owner_unit=Unit(unit_id="A", monthly_rent=2300, rent_record="synthetic rent A"),
        tenant_unit=Unit(unit_id="B", monthly_rent=2150, rent_record="synthetic rent B"),
        annual_taxes=9300, annual_insurance=2400, monthly_maintenance=275, monthly_capital_reserve=210,
        monthly_utilities=90, upfront_repairs=8000, vacancy=0.06, management=0.08,
        down_payment=0.20, closing_costs=0.03, annual_rate=0.065, years=30,
    )


async def house(_: Closed) -> HouseResult:
    deal = two_family()
    return HouseResult(
        **DEMO, analysis=underwrite(deal), assumed_unit_rents=[deal.owner_unit.monthly_rent, deal.tenant_unit.monthly_rent],
        assumed_price=deal.price, vacancy=deal.vacancy, management=deal.management, mortgage_rate=deal.annual_rate,
        down_payment=deal.down_payment, term_years=deal.years,
    )


async def acquisitions(args: Screen) -> AcquisitionResult:
    screened = await markets(args)
    benchmark = min(screened.ranked, key=lambda item: item.price, default=None)
    comparison = None
    profile = example_profile()
    deal = two_family()
    ready, review, _ = separate_two_family({
        "two-family-a": deal,
        "two-family-b": deal.model_copy(update={
            "legal_status": "unconfirmed", "legal_record": None, "tenant_unit": Unit(unit_id="B"),
        }),
    })
    watch = []
    if "Stamford, CT" in args.markets:
        detached = PropertyListing(
            id="demo-detached", provider="demo", address="Example only", city="Stamford", state="CT",
            price=535000, bedrooms=3, bathrooms=2, property_type="Single Family",
            hoa_monthly=0, hoa_source="verified",
        )
        record = detached_history(
            detached, profile, date(2025, 3, 1),
            [PricePoint(observed=date(2025, 1, 1), price_usd=550000)],
            detached=True, detached_record="simulated",
        )
        if record:
            watch.append(WatchExample(market="Stamford, CT", history=record))
    if benchmark:
        condo = CondoBenchmark(
            price=benchmark.price, monthly_cost=benchmark.monthly_cost, cash_required=benchmark.cash_required,
            down_payment=profile.primary_down_payment_pct, annual_rate=profile.mortgage_rate, years=profile.mortgage_term_years,
        )
        comparison = compare(ready["two-family-a"], condo, ProjectionAssumptions(
            annual_appreciation=.025, annual_reinvestment_return=.05, sale_cost_rate=.06,
        ))
    return AcquisitionResult(
        **DEMO, benchmark=benchmark, best_three=[
            RankedCondo(**row.model_dump(), extra_cash_vs_benchmark=round(row.cash_required - benchmark.cash_required, 2))
            for row in screened.ranked[:3] if benchmark
        ], house=await house(Closed()), partial=screened.partial,
        two_family_review=review, detached_watchlist=watch,
        comparison=comparison, unresolved=[] if benchmark else ["No qualifying example condo"],
    )


class Macro(SyntheticResult):
    source: Literal["illustrative fallback"]
    as_of: None
    assumed_sofr: float


async def macro(_: Closed) -> Macro:
    return Macro(**DEMO, source="illustrative fallback", as_of=None, assumed_sofr=.04)


class Financing(SyntheticResult):
    cash_required: float
    gross_equity_sale: float
    tax_estimate: float
    sbloc_monthly_interest: float
    stressed_monthly_interest: float
    assumed_rate: float
    stressed_rate: float
    assumed_basis_fraction: float
    assumed_tax_rate: float


async def financing(args: Selected) -> Financing:
    needed = (await property_analysis(args)).listings[0].cash_required
    sale = estimate_gross_sale_for_net_cash(net_cash_needed=needed, weighted_average_cost_basis_pct=.6,
                                            capital_gains_tax_rate=.2)
    rate = (await macro(Closed())).assumed_sofr
    def loan(shock):
        return compute_sbloc_cashflow(loan_amount=needed, sofr_rate=rate + shock, broker_spread=.02,
                                      expected_monthly_rent=0, operating_expenses=0)
    base, stress = loan(0), loan(.03)
    return Financing(
        **DEMO, cash_required=needed, gross_equity_sale=round(sale.gross_sale_required, 2),
        tax_estimate=round(sale.capital_gains_tax_paid, 2), sbloc_monthly_interest=round(base.monthly_interest_payment, 2),
        stressed_monthly_interest=round(stress.monthly_interest_payment, 2), assumed_rate=base.annual_rate,
        stressed_rate=stress.annual_rate, assumed_basis_fraction=.6, assumed_tax_rate=.2,
    )


class Risk(SyntheticResult):
    horizon_months: int
    runs: int
    margin_call_probability: float
    assumed_return: float
    volatility: float
    maintenance_ltv: float


async def risk(args: Selected) -> Risk:
    needed = (await property_analysis(args)).listings[0].cash_required
    result = margin_call_probability(
        portfolio_value=example_profile().taxable_investments, loan_amount=needed,
        maintenance_ltv_max=.7, mu_annual=.06, sigma_annual=.22, horizon_months=36, runs=2000,
    )
    return Risk(**DEMO, horizon_months=result.horizon_months, runs=result.runs,
                margin_call_probability=result.breach_probability, assumed_return=.06,
                volatility=.22, maintenance_ltv=.7)


CATALOG = {
    "hearthline_list_searches": ("List fixed sample search IDs.", Searches, searches, Closed),
    "hearthline_get_matches": ("Show historical examples only.", Historical, history, SearchInput),
    "hearthline_analyze_property": ("Analyze a synthetic condo by ID.", Selection, property_analysis, Selected),
    "hearthline_compare_markets": ("Screen up to four synthetic condo markets with simulated walking times.", Markets, markets, Screen),
    "hearthline_compare_properties": ("Compare example monthly costs and cash needed.", Selection, properties, ComparisonInput),
    "hearthline_analyze_house_hack": ("Compare example owner and rental economics.", HouseResult, house, Closed),
    "hearthline_compare_acquisitions": ("Compare simulated opportunities to the cheapest qualifying sample condo.", AcquisitionResult, acquisitions, Screen),
    "hearthline_get_macro": ("Return a labeled illustrative rate only.", Macro, macro, Closed),
    "hearthline_compare_financing": ("Compare an example sale and interest-only credit line.", Financing, financing, Selected),
    "hearthline_simulate_risk": ("Simulate a synthetic margin-call scenario.", Risk, risk, Selected),
}
