import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx

from app.engine.property_matcher import analyze_property
from app.routes.product_models import FinancialProfile, PropertyListing, SearchCriteria
from app.services.transit import Evidence, LocalFootRouter, Point, STATIONS, screen_condos


class TransitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.router = AsyncMock()
        self.router.seconds.return_value = 900
        self.stations = {"Stamford, CT": replace(
            STATIONS["Stamford, CT"], entrance=Point(41.046, -73.54),
            entrance_evidence="test map", service_evidence="test timetable",
        )}
        self.facts = Evidence(
            ownership="condo", luxury=False, flexible_subletting=True,
            ownership_record="test deed", leasing_record="test bylaws", dues_record="test budget",
            assessment_record="test minutes", fee_inclusions="test schedule", tax_record="test levy",
            luxury_record="test classification",
        )

    def match(self, identifier="a", **changes):
        item = PropertyListing(
            id=identifier, provider="fixture", address="Synthetic", city="Stamford", state="CT",
            property_type="Condo", price=320000, bedrooms=2, bathrooms=1, latitude=41.05, longitude=-73.5,
            hoa_monthly=200, hoa_source="verified",
        ).model_copy(update=changes)
        return analyze_property(item, SearchCriteria(), FinancialProfile())

    async def test_missing_entrance_does_not_use_the_station_point(self):
        result = await screen_condos([self.match()], {}, self.router)
        self.router.seconds.assert_not_awaited()
        self.assertIn("station entrance", result.review[0].unresolved)
        self.assertFalse(result.eligible)

    async def test_cost_then_walk_then_flexibility_and_truncation(self):
        rows = [self.match(str(i), price=310000 if i == 2 else 320000) for i in range(6)]
        facts = {("fixture", str(i)): self.facts for i in range(6)}
        facts["fixture", "0"] = replace(self.facts, flexible_subletting=False)
        self.router.seconds.side_effect = [600, 600, 899, 901, 501]
        result = await screen_condos(rows, facts, self.router, stations=self.stations, request_limit=5)
        self.assertEqual([r.match.listing.id for r in result.eligible], ["2", "4", "1", "0"])
        self.assertEqual(result.excluded, 1)
        self.assertTrue(result.truncated)
        self.assertEqual(result.review[0].unresolved, ("routing budget",))

    async def test_luxury_coop_and_unverified_dues(self):
        rows = [self.match("lux"), self.match("coop", property_type="Co-op"), self.match("fee", hoa_source="reported")]
        facts = {
            ("fixture", "lux"): replace(self.facts, luxury=True),
            ("fixture", "coop"): replace(self.facts, ownership="coop"),
            ("fixture", "fee"): self.facts,
        }
        result = await screen_condos(rows, facts, self.router, stations=self.stations)
        self.assertEqual(result.excluded, 2)
        self.assertEqual(result.review[0].unresolved, ("dues",))
        allowed = await screen_condos(rows, facts, self.router, stations=self.stations, allow_coops=True)
        self.assertEqual([r.match.listing.id for r in allowed.eligible], ["coop"])
        facts["fixture", "coop"] = replace(self.facts, ownership="coop", leasing_record=None)
        denied = await screen_condos(rows, facts, self.router, stations=self.stations, allow_coops=True)
        self.assertFalse(denied.eligible)

    async def test_reported_dues_require_an_identical_documented_amount(self):
        row = self.match("reported", hoa_source="reported")
        for fee, record, expected in ((None, "ledger", False), (201, "ledger", False),
                                      (200, "  ", False), (200, "ledger", True)):
            with self.subTest(fee=fee, record=record):
                facts = replace(self.facts, verified_monthly_dues=fee, dues_record=record)
                result = await screen_condos([row], {("fixture", "reported"): facts}, self.router,
                                             stations=self.stations)
                self.assertEqual(bool(result.eligible), expected)
                if not expected:
                    self.assertIn("dues", result.review[0].unresolved)
        self.assertEqual(row.listing.hoa_source, "reported")

    async def test_driving_results_never_count_as_a_walk(self):
        for mode, expected in [("driving", None), ("walking", 612)]:
            response = httpx.Response(200, request=httpx.Request("GET", "http://127.0.0.1"), json={
                "code": "Ok", "routes": [{"duration": 612, "legs": [{"steps": [{"mode": mode}]}]}],
            })
            with patch("httpx.AsyncClient.get", return_value=response) as get:
                actual = await LocalFootRouter().seconds(Point(41, -73), Point(42, -74))
                self.assertEqual(actual, expected)
                self.assertIn("/route/v1/foot/", get.call_args.args[0])
