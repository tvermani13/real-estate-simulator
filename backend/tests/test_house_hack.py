import unittest

from pydantic import ValidationError

from app.engine.acquisition_comparison import CondoBenchmark, ProjectionAssumptions, compare
from app.engine.house_hack import TwoFamily, Unit, underwrite


def fixture(**changes):
    return TwoFamily(**{
        "price": 600_000, "legal_status": "municipal_two_unit", "legal_record": "test permit",
        "owner_unit": Unit(unit_id="one", monthly_rent=2100, rent_record="test lease one"),
        "tenant_unit": Unit(unit_id="two", monthly_rent=2400, rent_record="test lease two"),
        "annual_taxes": 7200, "annual_insurance": 1800, "monthly_maintenance": 200,
        "monthly_capital_reserve": 150, "monthly_utilities": 50, "upfront_repairs": 5000,
        "vacancy": 0.1, "management": 0.1, "down_payment": 0.2, "closing_costs": 0.03,
        "annual_rate": 0, "years": 20, **changes,
    })


FLAT = ProjectionAssumptions(annual_appreciation=0, annual_reinvestment_return=0, sale_cost_rate=0)
CONDO = CondoBenchmark(price=300000, monthly_cost=2000, cash_required=69000, down_payment=.2, annual_rate=0, years=20)


class HouseHackTests(unittest.TestCase):
    def test_legal_status_and_both_rent_records_are_required(self):
        for deal in (fixture(legal_record=" "), fixture(legal_status="unconfirmed"), fixture(legal_status="ineligible"),
                     fixture(tenant_unit=Unit(unit_id="two", monthly_rent=2400)), fixture(owner_unit=Unit(unit_id="one"))):
            self.assertTrue(deal.missing)
            with self.assertRaises(ValueError):
                underwrite(deal)
        with self.assertRaises(ValidationError):
            fixture(owner_unit=Unit(unit_id="TWO"))

    def test_owner_rental_downside_and_break_even(self):
        result = underwrite(fixture())
        self.assertEqual(result.cash_required, 143000)
        self.assertEqual(result.principal_and_interest, 2000)
        self.assertEqual(result.net_owner_cost, 1206)
        self.assertEqual(result.net_owner_cost_rent_down_10pct, 1400.4)
        self.assertEqual(result.fully_rented.noi, 2645)
        self.assertEqual(result.fully_rented.dscr, 1.3225)
        self.assertEqual(result.fully_rented.cash_flow, 495)
        self.assertEqual(result.fully_rented.annual_cash_on_cash, round(495 * 12 / 143000, 6))
        self.assertEqual(result.fully_rented_rent_down_10pct.cash_flow, 130.5)
        self.assertEqual(result.break_even_gross_rent, 3888.89)

    def test_cost_and_wealth_deltas(self):
        result = compare(fixture(), CONDO, FLAT)
        self.assertEqual(result.incremental_cash, 74000)
        self.assertEqual(result.monthly_savings, 794)
        self.assertEqual(result.annual_savings_yield, round(794 * 12 / 74000, 6))
        self.assertEqual(result.monthly_break_even_rent_vs_condo, 1419.75)
        self.assertEqual(result.five_year.wealth_difference, 120000 - 74000 + 794 * 60)
        self.assertEqual(result.ten_year.wealth_difference_rent_down_10pct, 180000 - 74000 + 599.6 * 120)

    def test_zero_debt_no_incremental_cash_and_short_mortgage(self):
        self.assertIsNone(underwrite(fixture(down_payment=1)).fully_rented.dscr)
        for capital in (143000, 150000):
            other = CONDO.model_copy(update={"cash_required": capital})
            self.assertIsNone(compare(fixture(), other, FLAT).annual_savings_yield)
        short = compare(fixture(years=5), CONDO, FLAT)
        self.assertAlmostEqual(short.ten_year.wealth_difference, compare(fixture(), CONDO, FLAT).ten_year.wealth_difference)

    def test_compounding_and_reinvestment(self):
        assumptions = ProjectionAssumptions(annual_appreciation=.03, annual_reinvestment_return=.05, sale_cost_rate=.06)
        plan = compare(fixture(annual_rate=.06), CONDO, assumptions)
        self.assertEqual(plan.ten_year.incremental_cash_future_value, round(74000 * 1.05 ** 10, 2))
        self.assertGreater(plan.five_year.wealth_difference, plan.five_year.wealth_difference_rent_down_10pct)
