"""Deterministic two-unit economics. Evidence comes from the trusted review layer only."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.engine.affordability import monthly_mortgage_payment


class ClosedModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Unit(ClosedModel):
    unit_id: str = Field(min_length=1, max_length=50)
    monthly_rent: float | None = Field(default=None, gt=0, le=100_000)
    rent_record: str | None = Field(default=None, max_length=200)


class TwoFamily(ClosedModel):
    price: float = Field(gt=0, le=50_000_000)
    legal_status: Literal["municipal_two_unit", "equivalent_two_unit", "unconfirmed", "ineligible"]
    legal_record: str | None = Field(default=None, max_length=200)
    owner_unit: Unit
    tenant_unit: Unit
    annual_taxes: float = Field(ge=0)
    annual_insurance: float = Field(ge=0)
    monthly_maintenance: float = Field(ge=0)
    monthly_capital_reserve: float = Field(ge=0)
    monthly_utilities: float = Field(ge=0)
    upfront_repairs: float = Field(ge=0)
    vacancy: float = Field(ge=0, lt=1)
    management: float = Field(ge=0, lt=1)
    down_payment: float = Field(gt=0, le=1)
    closing_costs: float = Field(ge=0, le=0.20)
    annual_rate: float = Field(ge=0, le=0.30)
    years: int = Field(ge=5, le=40)

    @model_validator(mode="after")
    def distinct_units(self):
        if self.owner_unit.unit_id.strip().casefold() == self.tenant_unit.unit_id.strip().casefold():
            raise ValueError("Rent evidence must identify two distinct units")
        return self

    @property
    def missing(self) -> list[str]:
        gaps = []
        if self.legal_status not in {"municipal_two_unit", "equivalent_two_unit"} or not (self.legal_record or "").strip():
            gaps.append("legal two-unit record")
        for label, unit in (("owner", self.owner_unit), ("tenant", self.tenant_unit)):
            if unit.monthly_rent is None or not (unit.rent_record or "").strip():
                gaps.append(f"{label} unit rent evidence")
        return gaps


class RentalCase(ClosedModel):
    gross_rent: float
    collected_rent: float
    management: float
    noi: float
    cash_flow: float
    dscr: float | None
    annual_cash_on_cash: float


class Analysis(ClosedModel):
    cash_required: float
    principal_and_interest: float
    monthly_operating_cost: float
    monthly_capital_reserve: float
    net_owner_cost: float
    net_owner_cost_rent_down_10pct: float
    fully_rented: RentalCase
    fully_rented_rent_down_10pct: RentalCase
    break_even_gross_rent: float


def underwrite(deal: TwoFamily) -> Analysis:
    if deal.missing:
        raise ValueError("Requires verified legal status and unit-specific rent evidence")
    tenant, owner = deal.tenant_unit.monthly_rent, deal.owner_unit.monthly_rent
    payment = monthly_mortgage_payment(deal.price * (1 - deal.down_payment), deal.annual_rate, deal.years)
    cash = deal.price * (deal.down_payment + deal.closing_costs) + deal.upfront_repairs
    operating = (deal.annual_taxes + deal.annual_insurance) / 12 + deal.monthly_maintenance + deal.monthly_utilities
    fixed = operating + deal.monthly_capital_reserve + payment
    retained = (1 - deal.vacancy) * (1 - deal.management)

    def rented(gross: float) -> RentalCase:
        collected = gross * (1 - deal.vacancy)
        management = collected * deal.management
        # NOI excludes debt service and the separate replacement reserve.
        noi = collected - management - operating
        flow = noi - payment - deal.monthly_capital_reserve
        return RentalCase(
            gross_rent=round(gross, 2), collected_rent=round(collected, 2),
            management=round(management, 2), noi=round(noi, 2), cash_flow=round(flow, 2),
            dscr=round(noi / payment, 4) if payment > 0 else None,
            annual_cash_on_cash=round(flow * 12 / cash, 6),
        )

    return Analysis(
        cash_required=round(cash, 2), principal_and_interest=round(payment, 2),
        monthly_operating_cost=round(operating, 2), monthly_capital_reserve=deal.monthly_capital_reserve,
        net_owner_cost=round(fixed - tenant * retained, 2),
        net_owner_cost_rent_down_10pct=round(fixed - tenant * 0.90 * retained, 2),
        fully_rented=rented(tenant + owner), fully_rented_rent_down_10pct=rented(0.90 * (tenant + owner)),
        break_even_gross_rent=round(fixed / retained, 2),
    )
