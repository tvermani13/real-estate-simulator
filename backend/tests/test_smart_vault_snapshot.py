from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


class SmartVaultSnapshotSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_settings = {
            "database_path": settings.database_path,
            "smart_vault_url": settings.smart_vault_url,
            "smart_vault_api_token": settings.smart_vault_api_token,
            "rate_limit_enabled": settings.rate_limit_enabled,
            "registration_enabled": settings.registration_enabled,
        }
        settings.database_path = str(Path(self.temporary_directory.name) / "test.db")
        settings.smart_vault_url = "http://127.0.0.1:3001"
        settings.smart_vault_api_token = "owner-sv-token"
        settings.rate_limit_enabled = False
        settings.registration_enabled = True
        app.state.rate_limiter.reset()
        self.client_context = TestClient(app)
        self.client = self.client_context.__enter__()
        resp = self.client.post(
            "/api/auth/register",
            json={"name": "Owner", "email": "owner@example.com", "password": "ownerpassword123"},
        )
        self.assertEqual(resp.status_code, 201, resp.text)

    def tearDown(self) -> None:
        self.client_context.__exit__(None, None, None)
        for key, value in self.original_settings.items():
            setattr(settings, key, value)
        app.state.rate_limiter.reset()
        self.temporary_directory.cleanup()

    def test_sync_imports_balances_preserves_unknowns_and_honors_manual_overrides(self) -> None:
        snap1 = {
            "contractVersion": "2026-12-14.financial-snapshot.v1",
            "snapshotId": "snap_1111111111111111",
            "asOf": "2026-12-14T20:00:00.000Z",
            "currency": "USD",
            "totals": {
                "liquidCash": 85000,
                "taxableInvestments": 410000,
                "retirementAssets": 225000,
                "otherAssets": 15000,
                "totalLiabilities": 12000,
                "monthlyTakeHomeIncome": 11500,
                "monthlyLivingExpenses": 4800,
            },
            "unknownFields": ["annualGrossIncome", "creditScore", "monthlyDebtPayments"],
            "coverage": {"accountCount": 5, "nonUsdAccountsExcluded": 0},
        }

        with patch("app.routes.product.fetch_financial_snapshot", new=AsyncMock(return_value=snap1)):
            res = self.client.post("/api/profile/sync-smart-vault", json={})
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["snapshot_id"], "snap_1111111111111111")
        self.assertEqual(body["profile"]["liquid_cash"], 85000)
        self.assertEqual(body["profile"]["taxable_investments"], 410000)
        self.assertEqual(body["profile"]["retirement_assets"], 225000)
        # Unknown fields stay untouched (never fabricated)
        self.assertEqual(body["profile"]["annual_gross_income"], 180000)
        self.assertEqual(body["profile"]["credit_score"], 760)
        self.assertEqual(body["unknown_fields"], ["annualGrossIncome", "creditScore", "monthlyDebtPayments"])

        # User manually overrides liquid_cash to 100000 (e.g., modeling a bonus)
        profile = body["profile"]
        profile["liquid_cash"] = 100000
        put_res = self.client.put("/api/profile", json=profile)
        self.assertEqual(put_res.status_code, 200)

        # Later sync updates taxable_investments to 430000 while preserving the manual liquid_cash override
        snap2 = {
            **snap1,
            "snapshotId": "snap_2222222222222222",
            "asOf": "2026-12-20T20:00:00.000Z",
            "totals": {**snap1["totals"], "liquidCash": 90000, "taxableInvestments": 430000},
        }
        with patch("app.routes.product.fetch_financial_snapshot", new=AsyncMock(return_value=snap2)):
            res2 = self.client.post("/api/profile/sync-smart-vault", json={"preserve_overrides": True})
        self.assertEqual(res2.status_code, 200, res2.text)
        body2 = res2.json()
        self.assertEqual(body2["profile"]["liquid_cash"], 100000)
        self.assertEqual(body2["profile"]["taxable_investments"], 430000)
        self.assertIn("liquid_cash", body2["preserved_override_fields"])

    def test_sync_returns_503_when_smart_vault_not_configured(self) -> None:
        settings.smart_vault_url = None
        res = self.client.post("/api/profile/sync-smart-vault", json={})
        self.assertEqual(res.status_code, 503)
