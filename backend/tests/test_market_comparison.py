import asyncio
import unittest
from unittest.mock import AsyncMock

from app.routes.product_models import FinancialProfile
from app.services.market_comparison import compare_markets
from app.services.property_providers import DemoPropertyProvider, PropertyProviderError, ProviderQuotaError, RentCastPropertyProvider

CITIES = ["Stamford, CT", "Norwalk, CT"]


def row(identifier, city="Stamford", fee=250, **changes):
    return {
        "id": identifier, "city": city, "state": "CT", "formattedAddress": identifier + " Test Lane",
        "propertyType": "Condo", "price": 300000, "hoa": {"fee": fee},
        "bedrooms": 2, "bathrooms": 1, **changes,
    }


class MarketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = RentCastPropertyProvider("synthetic")
        self.profile = FinancialProfile()

    async def test_round_robin_paging_duplicate_filtering_missing_dues_and_cost_order(self):
        self.provider._get = AsyncMock(side_effect=[
            [row("1"), row("2", fee=None), row("3", fee=401)],
            [row("4", "Norwalk", fee=100), row("5", "Norwalk", price=500000)],
            [row("1"), row("other", formattedAddress="1 Test Lane")],
        ])
        result = await compare_markets(self.provider, self.profile, CITIES, page_size=3)
        self.assertFalse(result.partial)
        self.assertEqual([m.listing.id for m in result.candidates], ["4", "1"])
        self.assertEqual([m.listing.id for m in result.missing], ["2"])
        self.assertEqual(result.coverage[0].duplicates, 2)
        self.assertEqual(result.coverage[0].above_fee_limit, 1)
        self.assertEqual(result.coverage[1].outside_filters, 1)
        self.assertEqual([c.args[1]["offset"] for c in self.provider._get.await_args_list], [0, 0, 3])
        self.assertTrue(all(c.args[0] == "/listings/sale" for c in self.provider._get.await_args_list))

    async def test_zero_partial_unavailable_and_quota_are_distinct(self):
        for failure, status in [(PropertyProviderError(), "unavailable"), (ProviderQuotaError(), "quota")]:
            self.provider._get = AsyncMock(side_effect=[[], failure])
            result = await compare_markets(self.provider, self.profile, CITIES)
            self.assertTrue(result.partial)
            self.assertEqual([c.status for c in result.coverage], ["complete", status])
        self.provider._get = AsyncMock(side_effect=[[row("1")], [row("2", "Norwalk")]])
        partial = await compare_markets(self.provider, self.profile, CITIES, page_size=1, max_requests=2)
        self.assertEqual([c.status for c in partial.coverage], ["truncated", "truncated"])
        self.assertEqual(len(partial.candidates), 2)
        self.assertEqual(self.provider._get.await_count, 2)

    async def test_budget_limits_and_deadline(self):
        async def slow(*_):
            await asyncio.sleep(5)
        self.provider._get = AsyncMock(side_effect=slow)
        result = await compare_markets(self.provider, self.profile, CITIES, seconds=0.01)
        self.assertEqual([c.status for c in result.coverage], ["timeout", "timeout"])
        self.assertEqual(self.provider._get.await_count, 1)
        for markets in ([], CITIES * 3, [CITIES[0], CITIES[0].lower()]):
            with self.assertRaises(ValueError):
                await compare_markets(self.provider, self.profile, markets)

    async def test_malformed_data_and_demo_labels(self):
        self.provider._get = AsyncMock(return_value=[None, {}, row("1", price="NaN")])
        result = await compare_markets(self.provider, self.profile, CITIES[:1])
        self.assertEqual(result.coverage[0].invalid, 3)
        self.assertTrue(result.partial)
        demo = await compare_markets(DemoPropertyProvider(), self.profile, CITIES)
        self.assertEqual(demo.mode, "demo")
        self.assertEqual(len(demo.candidates), 2)
