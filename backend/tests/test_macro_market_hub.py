from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.engine.fred import FredSeriesLatest
from app.engine.market_hub import MarketHubMacroSnapshot
from app.main import app


class MarketHubMacroTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_settings = {
            "database_path": settings.database_path,
            "market_hub_url": settings.market_hub_url,
            "fred_api_key": settings.fred_api_key,
            "rate_limit_enabled": settings.rate_limit_enabled,
            "registration_enabled": settings.registration_enabled,
        }
        settings.database_path = str(Path(self.temporary_directory.name) / "test.db")
        settings.market_hub_url = None
        settings.fred_api_key = None
        settings.rate_limit_enabled = False
        settings.registration_enabled = True
        app.state.rate_limiter.reset()
        self.client_context = TestClient(app)
        self.client = self.client_context.__enter__()
        resp = self.client.post(
            "/api/auth/register",
            json={"name": "Macro Tester", "email": "macro@example.com", "password": "macrotestpassword1"},
        )
        self.assertEqual(resp.status_code, 201, resp.text)

    def tearDown(self) -> None:
        self.client_context.__exit__(None, None, None)
        for key, value in self.original_settings.items():
            setattr(settings, key, value)
        app.state.rate_limiter.reset()
        self.temporary_directory.cleanup()

    def test_macro_uses_market_hub_when_configured(self) -> None:
        settings.market_hub_url = "http://127.0.0.1:4010"
        fake_snapshot = MarketHubMacroSnapshot(
            sofr_series_id="SOFR",
            sofr_date="2026-12-14",
            sofr_value=0.0435,
            effr_series_id="EFFR",
            effr_date="2026-12-14",
            effr_value=0.0433,
            treasury_as_of_date="2026-12-14",
            treasury_nominal={"2Y": 0.0412, "10Y": 0.0428, "30Y": 0.0451},
        )
        with patch("app.routes.api.fetch_macro_from_market_hub", new=AsyncMock(return_value=fake_snapshot)):
            res = self.client.get("/api/macro")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["source"], "market-hub")
        self.assertEqual(body["sofr"], {"series_id": "SOFR", "date": "2026-12-14", "value": 0.0435})
        self.assertEqual(body["effr"], {"series_id": "EFFR", "date": "2026-12-14", "value": 0.0433})
        self.assertEqual(body["treasury_curve"]["nominal"]["10Y"], 0.0428)

    def test_macro_falls_back_to_fred_when_market_hub_unavailable(self) -> None:
        settings.market_hub_url = "http://127.0.0.1:4010"
        settings.fred_api_key = "demo-fred-key"
        with (
            patch("app.routes.api.fetch_macro_from_market_hub", new=AsyncMock(side_effect=RuntimeError("hub down"))),
            patch(
                "app.routes.api.fetch_latest_observation",
                new=AsyncMock(
                    side_effect=[
                        FredSeriesLatest(series_id="SOFR", date="2026-12-13", value=4.40),
                        FredSeriesLatest(series_id="EFFR", date="2026-12-13", value=4.33),
                    ]
                ),
            ),
        ):
            res = self.client.get("/api/macro")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["source"], "fred")
        self.assertAlmostEqual(body["sofr"]["value"], 0.044)
        self.assertAlmostEqual(body["effr"]["value"], 0.0433)

    def test_macro_falls_back_to_placeholders_when_both_unavailable(self) -> None:
        settings.market_hub_url = "http://127.0.0.1:4010"
        settings.fred_api_key = None
        with patch("app.routes.api.fetch_macro_from_market_hub", new=AsyncMock(side_effect=RuntimeError("hub down"))):
            res = self.client.get("/api/macro")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["source"], "fallback")
