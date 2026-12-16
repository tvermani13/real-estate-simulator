import unittest
from datetime import date

from app.engine.house_hack import Unit
from app.routes.product_models import FinancialProfile, PropertyListing
from app.services.house_watch import PricePoint, detached_history, separate_two_family
from tests.test_house_hack import fixture


class HouseWatchTests(unittest.TestCase):
    def setUp(self):
        self.listing = PropertyListing(
            id="private-id", provider="demo", address="private-address", city="Example", state="CT",
            price=290000, bedrooms=2, bathrooms=2, property_type="Single Family",
            hoa_monthly=0, hoa_source="verified",
        )
        self.prior = [PricePoint(observed=date(2025, 2, 1), price_usd=300000),
                      PricePoint(observed=date(2025, 1, 1), price_usd=310000)]

    def watch(self, **changes):
        return detached_history(**{
            "listing": self.listing, "profile": FinancialProfile(), "observed": date(2025, 3, 1),
            "prior": self.prior, "detached": True, "detached_record": "private-record", **changes,
        })

    def test_passive_history_and_verified_zero_dues(self):
        result = self.watch()
        self.assertEqual(result.change_usd, -20000)
        self.assertTrue(result.fits_budget)
        self.assertFalse(result.active_confirmed)
        self.assertFalse(self.watch(profile=FinancialProfile(liquid_cash=10)).fits_budget)
        self.assertNotIn("private", result.model_dump_json())
        self.assertIsNone(self.watch(prior=[]).change_usd)
        for source in ("unknown", "reported"):
            uncertain = self.watch(listing=self.listing.model_copy(update={"hoa_source": source}))
            self.assertIsNone(uncertain.monthly_cost_usd)
            self.assertIsNone(uncertain.fits_budget)
            self.assertEqual(uncertain.unresolved, ["dues"])

    def test_status_and_observation_order(self):
        for changes in ({"detached": None}, {"detached": False}, {"detached_record": " "},
                        {"listing": self.listing.model_copy(update={"property_type": "Townhouse"})}):
            self.assertIsNone(self.watch(**changes))
        for prior in ([self.prior[0]] * 2, [self.prior[0]] * 12,
                      [PricePoint(observed=date(2025, 3, 2), price_usd=300000)]):
            with self.assertRaises(ValueError):
                self.watch(prior=prior)

    def test_two_family_triage_releases_no_unverified_economics(self):
        ready, pending, excluded = separate_two_family({
            "candidate": fixture(),
            "unknown": fixture(legal_status="unconfirmed", legal_record="private listing claim"),
            "missing": fixture(tenant_unit=Unit(unit_id="two")),
            "denied": fixture(legal_status="ineligible"),
        })
        self.assertEqual(list(ready), ["candidate"])
        self.assertEqual(excluded, 1)
        self.assertEqual(pending[0].missing, ["legal two-unit record"])
        self.assertEqual(pending[1].missing, ["tenant unit rent evidence"])
        self.assertNotIn("private", pending[0].model_dump_json())
        with self.assertRaises(ValueError):
            separate_two_family({str(k): fixture() for k in range(21)})
