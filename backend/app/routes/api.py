from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter

from app.core.auth import CurrentPrincipal
from app.core.config import settings
from app.core.database import database_readiness
from app.engine.fred import fetch_latest_observation
from app.engine.market_hub import fetch_macro_from_market_hub

from app.engine.monte_carlo import margin_call_probability
from app.engine.sbloc_cashflow import compute_sbloc_cashflow, stress_test_rates
from app.engine.tax_drag import estimate_gross_sale_for_net_cash, ten_year_opportunity_cost
from app.routes.models import (
    RiskHorizonResult,
    RiskRequest,
    RiskResponse,
    ScenarioARequest,
    ScenarioAResponse,
    ScenarioBRequest,
    ScenarioBResponse,
    StressRow,
)


router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)


@router.get("/health")
def health() -> dict:
    return {"ok": True, "version": settings.app_version}


@router.get("/ready")
def ready() -> dict:
    return {
        "ok": True,
        "database": database_readiness(),
        "property_provider_configured": bool(settings.rentcast_api_key),
    }


def _fallback_macro() -> dict:
    return {
        "sofr": {"series_id": settings.sofr_series_id, "date": None, "value": 0.05},
        "effr": {"series_id": settings.effr_series_id, "date": None, "value": 0.053},
        "source": "fallback",
    }


@router.get("/macro")
async def macro(_principal: CurrentPrincipal) -> dict:
    """
    Macro indicators used in the UI banner.
    Tries Market Hub first when MARKET_HUB_URL is configured (keyless NY Fed + U.S. Treasury),
    then falls back to FRED (if FRED_API_KEY is set), and finally to placeholders.
    """
    if settings.market_hub_url:
        try:
            hub = await fetch_macro_from_market_hub(
                base_url=settings.market_hub_url,
                sofr_series_id=settings.sofr_series_id,
                effr_series_id=settings.effr_series_id,
                timeout_seconds=settings.market_hub_timeout_seconds,
            )
            payload: dict = {
                "sofr": {
                    "series_id": hub.sofr_series_id,
                    "date": hub.sofr_date,
                    "value": hub.sofr_value,
                },
                "effr": {
                    "series_id": hub.effr_series_id,
                    "date": hub.effr_date,
                    "value": hub.effr_value,
                },
                "source": "market-hub",
            }
            if hub.treasury_nominal:
                payload["treasury_curve"] = {
                    "as_of_date": hub.treasury_as_of_date,
                    "nominal": hub.treasury_nominal,
                }
            return payload
        except Exception:
            logger.exception("Market Hub macro fetch failed; trying FRED or fallback")

    if not settings.fred_api_key:
        return _fallback_macro()

    try:
        sofr_latest, effr_latest = await asyncio.gather(
            fetch_latest_observation(
                api_key=settings.fred_api_key, series_id=settings.sofr_series_id
            ),
            fetch_latest_observation(
                api_key=settings.fred_api_key, series_id=settings.effr_series_id
            ),
        )
    except Exception:
        logger.exception("FRED refresh failed; serving fallback macro rates")
        return _fallback_macro()

    def normalize_rate(v: float | None) -> float | None:
        # FRED commonly reports rates in percent (e.g. 5.33 means 5.33%).
        # The frontend expects decimals for `formatPct` (e.g. 0.0533).
        if v is None:
            return None
        return v / 100.0 if v > 1.0 else v

    return {
        "sofr": {
            "series_id": sofr_latest.series_id,
            "date": sofr_latest.date,
            "value": normalize_rate(sofr_latest.value),
        },
        "effr": {
            "series_id": effr_latest.series_id,
            "date": effr_latest.date,
            "value": normalize_rate(effr_latest.value),
        },
        "source": "fred",
    }


@router.post("/scenario-a")
def scenario_a(req: ScenarioARequest, _principal: CurrentPrincipal) -> ScenarioAResponse:
    r = estimate_gross_sale_for_net_cash(
        net_cash_needed=req.deal.down_payment_required,
        weighted_average_cost_basis_pct=req.portfolio.weighted_average_cost_basis_pct,
        capital_gains_tax_rate=req.capital_gains_tax_rate,
    )
    opp = ten_year_opportunity_cost(
        gross_sale_amount=r.gross_sale_required,
        annual_equity_return=req.portfolio.expected_equity_return_annual,
        years=10,
    )
    return ScenarioAResponse(
        gross_sale_required=r.gross_sale_required,
        capital_gains_tax_paid=r.capital_gains_tax_paid,
        estimated_capital_gains_realized=r.estimated_capital_gains_realized,
        ten_year_opportunity_cost=opp,
    )


@router.post("/scenario-b")
def scenario_b(req: ScenarioBRequest, _principal: CurrentPrincipal) -> ScenarioBResponse:
    base = compute_sbloc_cashflow(
        loan_amount=req.loan_amount,
        sofr_rate=req.sofr_rate,
        broker_spread=req.broker_spread,
        expected_monthly_rent=req.deal.expected_monthly_rent,
        operating_expenses=req.deal.operating_expenses,
    )

    stressed_rows: list[StressRow] = []
    for sofr in stress_test_rates(base_sofr=req.sofr_rate):
        row = compute_sbloc_cashflow(
            loan_amount=req.loan_amount,
            sofr_rate=sofr,
            broker_spread=req.broker_spread,
            expected_monthly_rent=req.deal.expected_monthly_rent,
            operating_expenses=req.deal.operating_expenses,
        )
        stressed_rows.append(
            StressRow(
                sofr_rate=sofr,
                annual_rate=row.annual_rate,
                monthly_interest_payment=row.monthly_interest_payment,
                net_cashflow_monthly=row.net_cashflow_monthly,
            )
        )

    return ScenarioBResponse(
        base=StressRow(
            sofr_rate=req.sofr_rate,
            annual_rate=base.annual_rate,
            monthly_interest_payment=base.monthly_interest_payment,
            net_cashflow_monthly=base.net_cashflow_monthly,
        ),
        stressed=stressed_rows,
    )


@router.post("/risk")
def risk(req: RiskRequest, _principal: CurrentPrincipal) -> RiskResponse:
    danger_value = req.loan_amount / req.maintenance_ltv_max if req.loan_amount > 0 else 0.0
    results: list[RiskHorizonResult] = []
    for horizon in req.horizons_months:
        r = margin_call_probability(
            portfolio_value=req.portfolio_value,
            loan_amount=req.loan_amount,
            maintenance_ltv_max=req.maintenance_ltv_max,
            mu_annual=req.mu_annual,
            sigma_annual=req.sigma_annual,
            horizon_months=horizon,
            runs=req.runs,
        )
        results.append(
            RiskHorizonResult(
                horizon_months=r.horizon_months,
                breach_probability=r.breach_probability,
                breach_count=r.breach_count,
                runs=r.runs,
                ending_value_sample=r.ending_value_sample,
                ending_value_percentiles=r.ending_value_percentiles,
                sample_size=len(r.ending_value_sample),
            )
        )
    return RiskResponse(danger_portfolio_value=float(danger_value), results=results)
