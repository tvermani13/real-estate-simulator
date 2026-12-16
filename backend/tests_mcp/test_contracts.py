"""Protocol-level checks against the standalone adapter, without a network or database."""

import json
import logging
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from app.engine.affordability import calculate_affordability
from app.mcp.server import audit, configure_logging, create_app
from app.mcp.tools import example_profile


class SyntheticContracts(unittest.TestCase):
    def setUp(self):
        for logger in (audit, logging.getLogger("mcp")):
            self.addCleanup(logger.setLevel, logger.level)
        configure_logging()
        self.client = self.enterContext(TestClient(
            create_app(), base_url="http://127.0.0.1:8765",
            headers={"Accept": "application/json, text/event-stream"},
        ))

    def rpc(self, method, params):
        response = self.client.post("/mcp", json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
        })
        self.assertEqual(response.status_code, 200)
        return response.json()["result"]

    def call(self, name, **args):
        result = self.rpc("tools/call", {"name": name, "arguments": args})
        self.assertFalse(result.get("isError"))
        data = result["structuredContent"]
        self.assertEqual(len(result["content"]), 1)
        self.assertEqual(result["content"][0]["type"], "text")
        self.assertEqual(set(result["content"][0]), {"type", "text"})
        self.assertEqual(json.loads(result["content"][0]["text"]), data)
        self.assertEqual(data["provider_mode"], "demo")
        self.assertEqual(data["profile_source"], "synthetic")
        return data

    def test_catalog_is_closed_and_read_only(self):
        tools = self.rpc("tools/list", {})["tools"]
        self.assertCountEqual([t["name"] for t in tools], [
            "hearthline_get_status", "hearthline_get_affordability", "hearthline_preview_scan",
        ])
        for tool in tools:
            self.assertEqual(tool["inputSchema"], {"type": "object", "properties": {}, "additionalProperties": False})
            self.assertFalse(tool["outputSchema"]["additionalProperties"])
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["annotations"]["openWorldHint"])
        self.assertEqual(self.call("hearthline_get_status"), {
            "profile_source": "synthetic", "provider_mode": "demo",
            "profile_as_of": None, "personalized_access": False,
        })

    def test_affordability_only_returns_allowed_engine_values(self):
        profile = example_profile()
        primary = calculate_affordability(profile).primary
        self.assertEqual(self.call("hearthline_get_affordability"), {
            "profile_source": "synthetic", "provider_mode": "demo", "purpose": "primary",
            "comfortable_min_usd": primary.comfortable_min, "comfortable_max_usd": primary.comfortable_max,
            "stretch_max_usd": primary.stretch_max, "monthly_budget_usd": primary.monthly_payment_budget,
            "mortgage_rate": profile.mortgage_rate, "term_years": profile.mortgage_term_years,
            "down_payment_fraction": profile.primary_down_payment_pct, "assumed_monthly_hoa_usd": 315,
        })

    def test_preview_never_uses_configured_provider_or_listing_text(self):
        with patch("app.services.property_providers.get_property_provider") as factory, \
                patch("app.services.property_providers.RentCastPropertyProvider.sale_listings") as live:
            preview = self.call("hearthline_preview_scan")
            self.assertEqual(self.call("hearthline_preview_scan"), preview)
            factory.assert_not_called()
            live.assert_not_called()
        self.assertEqual(set(preview), {"profile_source", "provider_mode", "market", "condos"})
        self.assertEqual(preview["market"], "Stamford, CT")
        self.assertTrue(0 < len(preview["condos"]) <= 5)
        for condo in preview["condos"]:
            self.assertEqual(set(condo), {
                "bedrooms", "price_usd", "assumed_monthly_hoa_usd", "monthly_housing_cost_usd",
                "cash_required_usd", "score",
            })
            self.assertGreaterEqual(condo["bedrooms"], 2)
            self.assertGreater(condo["assumed_monthly_hoa_usd"], 0)

    def test_no_write_tools_or_identity_profile_and_provider_arguments(self):
        marker = "private-marker@example.invalid"
        with self.assertLogs(level="INFO") as logs:
            for name in ("hearthline_get_status", "hearthline_get_affordability", "hearthline_preview_scan"):
                for key in ("owner_sub", "workspace_id", "profile", "provider", "access_token", marker):
                    rejected = self.rpc("tools/call", {"name": name, "arguments": {key: marker}})
                    self.assertTrue(rejected["isError"])
                    self.assertNotIn(marker, json.dumps(rejected))
            for name in ("hearthline_run_saved_scan", marker):
                self.assertTrue(self.rpc("tools/call", {"name": name})["isError"])
        self.assertNotIn(marker, str(logs.output))
        self.assertIn("Synthetic tool call rejected", str(logs.output))

    def test_engine_exceptions_never_reach_the_client(self):
        with (
            patch("app.mcp.tools.calculate_affordability", side_effect=ValueError("private-marker")),
            self.assertLogs(level="WARNING") as logs,
        ):
            result = self.rpc("tools/call", {"name": "hearthline_get_affordability"})
        self.assertTrue(result["isError"])
        self.assertNotIn("private-marker", json.dumps(result))
        self.assertNotIn("private-marker", str(logs.output))

    def test_transport_rejects_foreign_hosts_origins_and_oversized_requests(self):
        self.assertEqual(self.client.post("/mcp", json={}, headers={"host": "public.invalid"}).status_code, 421)
        self.assertEqual(self.client.post("/mcp", json={}, headers={"origin": "https://public.invalid"}).status_code, 403)
        self.assertEqual(self.client.post("/mcp", json={"oversize": "a" * 16384}).status_code, 413)
