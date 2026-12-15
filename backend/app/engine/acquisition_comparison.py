"""Housing-only wealth comparison on an equal starting capital and monthly budget."""

from pydantic import Field

from app.engine.affordability import monthly_mortgage_payment
from app.engine.house_hack import ClosedModel, TwoFamily, underwrite


class CondoBenchmark(ClosedModel):
    price: float = Field(gt=0)
    monthly_cost: float = Field(ge=0)
    cash_required: float = Field(gt=0)
    down_payment: float = Field(gt=0, le=1)
    annual_rate: float = Field(ge=0, le=0.30)
    years: int = Field(ge=5, le=40)


class ProjectionAssumptions(ClosedModel):
    annual_appreciation: float = Field(ge=-0.50, le=0.50)
    annual_reinvestment_return: float = Field(ge=-0.50, le=0.50)
    sale_cost_rate: float = Field(ge=0, le=0.20)


class Horizon(ClosedModel):
    years: int
    condo_equity_after_sale: float
    two_family_equity_after_sale: float
    incremental_cash_future_value: float
    invested_monthly_savings: float
    wealth_difference: float
    wealth_difference_rent_down_10pct: float


class Comparison(ClosedModel):
    incremental_cash: float
    monthly_savings: float
    downside_monthly_savings: float
    annual_savings_yield: float | None
    monthly_break_even_rent_vs_condo: float
    assumptions: ProjectionAssumptions
    five_year: Horizon
    ten_year: Horizon


def compare(deal: TwoFamily, condo: CondoBenchmark, assumptions: ProjectionAssumptions) -> Comparison:
    base = underwrite(deal)
    increment = round(base.cash_required - condo.cash_required, 2)
    savings = condo.monthly_cost - base.net_owner_cost
    downside = condo.monthly_cost - base.net_owner_cost_rent_down_10pct
    retained = (1 - deal.vacancy) * (1 - deal.management)
    house_payment = monthly_mortgage_payment(deal.price * (1 - deal.down_payment), deal.annual_rate, deal.years)
    condo_payment = monthly_mortgage_payment(condo.price * (1 - condo.down_payment), condo.annual_rate, condo.years)

    def horizon(years: int) -> Horizon:
        # Principal paydown is included in ending equity. Monthly savings are invested at month-end.
        house_balance = deal.price * (1 - deal.down_payment)
        condo_balance = condo.price * (1 - condo.down_payment)
        invested = stressed = 0.0
        monthly_growth = (1 + assumptions.annual_reinvestment_return) ** (1 / 12)
        for month in range(years * 12):
            house_due = house_payment if month < deal.years * 12 else 0
            condo_due = condo_payment if month < condo.years * 12 else 0
            house_balance = max(0.0, house_balance * (1 + deal.annual_rate / 12) - house_due)
            condo_balance = max(0.0, condo_balance * (1 + condo.annual_rate / 12) - condo_due)
            adjustment = (house_payment - house_due) - (condo_payment - condo_due)
            invested = invested * monthly_growth + savings + adjustment
            stressed = stressed * monthly_growth + downside + adjustment
        net_factor = (1 + assumptions.annual_appreciation) ** years * (1 - assumptions.sale_cost_rate)
        house_equity = deal.price * net_factor - house_balance
        condo_equity = condo.price * net_factor - condo_balance
        opportunity_cost = increment * (1 + assumptions.annual_reinvestment_return) ** years
        delta = house_equity - condo_equity - opportunity_cost
        return Horizon(
            years=years, condo_equity_after_sale=round(condo_equity, 2),
            two_family_equity_after_sale=round(house_equity, 2),
            incremental_cash_future_value=round(opportunity_cost, 2),
            invested_monthly_savings=round(invested, 2), wealth_difference=round(delta + invested, 2),
            wealth_difference_rent_down_10pct=round(delta + stressed, 2),
        )

    return Comparison(
        incremental_cash=increment, monthly_savings=round(savings, 2),
        downside_monthly_savings=round(downside, 2),
        annual_savings_yield=round(savings * 12 / increment, 6) if increment > 0 else None,
        monthly_break_even_rent_vs_condo=round(max(0, base.break_even_gross_rent - condo.monthly_cost / retained), 2),
        assumptions=assumptions, five_year=horizon(5), ten_year=horizon(10),
    )
