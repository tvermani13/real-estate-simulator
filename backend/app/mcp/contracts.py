"""Closed response schemas. Never serialize a profile, provider row or engine result wholesale."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SyntheticResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    profile_source: Literal["synthetic"]
    provider_mode: Literal["demo"]


class Status(SyntheticResult):
    personalized_access: Literal[False]
    profile_as_of: None


class Affordability(SyntheticResult):
    purpose: Literal["primary"]
    comfortable_min_usd: float
    comfortable_max_usd: float
    stretch_max_usd: float
    monthly_budget_usd: float
    mortgage_rate: float
    term_years: int
    down_payment_fraction: float
    assumed_monthly_hoa_usd: float


class Condo(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    bedrooms: float
    price_usd: float
    assumed_monthly_hoa_usd: float
    monthly_housing_cost_usd: float
    cash_required_usd: float
    score: float


class Preview(SyntheticResult):
    market: Literal["Stamford, CT"]
    condos: list[Condo] = Field(max_length=5)
