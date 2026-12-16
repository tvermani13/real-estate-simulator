from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.core.database import connection, json_dumps
from app.core.scope import Scope
from app.services.profile_provenance import read_profile


class SmartVaultSnapshotSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_settings = {
            "database_path": settings.database_path,
            "smart_vault_url": settings.smart_vault_url,
            "smart_vault_api_token": settings.smart_vault_api_token,
            "smart_vault_token_owner": settings.smart_vault_token_owner,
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
        self.scope = Scope.legacy(resp.json()["user"]["id"])
        settings.smart_vault_token_owner = f"legacy:{self.scope.user_id}"

    def tearDown(self) -> None:
        self.client_context.__exit__(None, None, None)
        for key, value in self.original_settings.items():
            setattr(settings, key, value)
        app.state.rate_limiter.reset()
        self.temporary_directory.cleanup()

    def test_configured_credential_is_exclusive_to_the_bound_account(self):
        status = "/api/profile/smart-vault-status"
        sync = "/api/profile/sync-smart-vault"
        owner = settings.smart_vault_token_owner
        response = self.client.get(status)
        self.assertTrue(response.json()["has_server_token"])
        self.assertIn("no-store", response.headers["cache-control"])
        fetch = AsyncMock(return_value={"snapshotId": "sample", "totals": {"liquidCash": 560}})
        with patch("app.routes.product.fetch_financial_snapshot", new=fetch):
            for value in (None, "", "legacy:", "legacy:*", f"platform:test:{self.scope.user_id}"):
                settings.smart_vault_token_owner = value
                self.assertFalse(self.client.get(status).json()["has_server_token"])
                self.assertEqual(self.client.post(sync, json={}).status_code, 401)
            settings.smart_vault_token_owner = owner
            self.assertEqual(self.client.post(sync, json={"access_token": " "}).status_code, 401)
            self.client.cookies.clear()
            second = self.client.post("/api/auth/register", json={
                "name": "Another", "email": "second@example.invalid", "password": "example12345",
            })
            self.assertEqual(second.status_code, 201)
            self.assertFalse(self.client.get(status).json()["has_server_token"])
            refused = self.client.post(sync, json={"user_id": self.scope.user_id, "owner": owner})
            self.assertEqual(refused.status_code, 401)
            fetch.assert_not_awaited()
            one_time = self.client.post(sync, json={"access_token": "temporary-example"})
            self.assertEqual(one_time.status_code, 200)
            self.assertEqual(fetch.await_args.kwargs["access_token"], "temporary-example")
            self.assertNotIn("temporary-example", one_time.text)
            self.assertNotIn("owner-sv-token", one_time.text)
            self.assertEqual(read_profile(self.scope).origins["liquid_cash"].source, "example")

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

    def test_registration_and_legacy_rows_need_explicit_confirmation(self) -> None:
        endpoint = "/api/profile/provenance"
        result = self.client.get(endpoint)
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json()["fields"]["liquid_cash"]["source"], "example")
        profile = self.client.get("/api/profile").json()
        self.client.put("/api/profile", json=profile)
        self.assertIsNone(read_profile(self.scope).for_analysis())
        with connection() as db:
            db.execute("UPDATE financial_profiles SET profile_json = ?", (json_dumps(profile),))
        self.assertEqual(self.client.get(endpoint).json()["fields"]["liquid_cash"]["source"], "missing")
        self.client.put("/api/profile?confirm_inputs=true", json={"liquid_cash": 100})
        self.assertIsNone(read_profile(self.scope).for_analysis())
        self.assertEqual(self.client.get(endpoint).json()["fields"]["liquid_cash"]["source"], "manual")
        self.client.put("/api/profile?confirm_inputs=true", json=profile)
        self.assertIsNotNone(read_profile(self.scope).for_analysis())
        self.assertEqual(self.client.get(endpoint).json()["unconfirmed"], [])

    def test_caller_cannot_forge_origins_or_snapshot(self) -> None:
        forged = {"snapshot_id": "forged", "contract_version": "v1", "synced_at": "x", "as_of": "x"}
        body = {"_provenance_v1": {"liquid_cash": {"source": "synced"}}, "smart_vault_snapshot": forged}
        self.assertIsNone(self.client.put("/api/profile", json=body).json()["smart_vault_snapshot"])
        self.assertIsNone(read_profile(self.scope).for_analysis())
        self.assertEqual(read_profile(self.scope).origins["liquid_cash"].source, "example")

    def test_sync_and_override_origins_survive_partial_saves_and_gaps(self) -> None:
        def sync(totals, unknown=(), preserve=True):
            snap = {"snapshotId": "demo", "totals": totals, "unknownFields": list(unknown)}
            with patch("app.routes.product.fetch_financial_snapshot", new=AsyncMock(return_value=snap)):
                res = self.client.post("/api/profile/sync-smart-vault", json={"preserve_overrides": preserve})
                self.assertEqual(res.status_code, 200)
            return read_profile(self.scope)

        record = sync({"liquidCash": 500, "monthlyTakeHomeIncome": 900})
        self.assertEqual(record.origins["liquid_cash"].source, "synced")
        self.assertIsNone(record.for_analysis())
        self.client.put("/api/profile", json={"liquid_cash": 555})
        record = sync({"monthlyTakeHomeIncome": 1000}, ["monthlyTakeHomeIncome"])
        self.assertEqual(record.origins["liquid_cash"].source, "override")
        self.assertEqual(record.origins["monthly_take_home_income"].source, "missing")
        self.assertEqual(record.profile.monthly_take_home_income, 900)
        self.assertEqual(sync({"liquidCash": 600}).profile.liquid_cash, 555)
        self.assertEqual(sync({"liquidCash": 600}, preserve=False).origins["liquid_cash"].source, "synced")

    def test_source_date_agrees_across_sync_profile_and_field_review(self):
        cases = ("2025-04-30T07:08:09.123Z", "2025-04-30T12:38:09+05:30", "2025-04-31T00:00:00Z",
                 "2999-01-01T00:00:00Z", "2025-04-30", "2025-04-30T12:00:00", "2025-04-30X00:00:00Z",
                 "2025-04-30T00:00:00+00:80", False, None)
        for i, date in enumerate(cases):
            with self.subTest(date=date):
                snap = {"snapshotId": "example", "asOf": date, "totals": {"liquidCash": 1234}}
                with patch("app.routes.product.fetch_financial_snapshot", new=AsyncMock(return_value=snap)):
                    result = self.client.post("/api/profile/sync-smart-vault", json={})
                self.assertEqual(result.status_code, 200)
                expected = date if i < 2 else ""
                self.assertEqual(result.json()["as_of"], expected)
                self.assertEqual(result.json()["profile"]["smart_vault_snapshot"]["as_of"], expected)
                saved = self.client.get("/api/profile").json()
                self.assertEqual(saved["smart_vault_snapshot"]["as_of"], expected)
                status = self.client.get("/api/profile/smart-vault-status").json()
                self.assertEqual(status["last_snapshot_as_of"], expected)
                origin = self.client.get("/api/profile/provenance").json()["fields"]["liquid_cash"]
                self.assertEqual(origin["source"], "synced")
                self.assertEqual(bool(origin["upstream_as_of"]), bool(expected))

        # Legacy dates that are in the past now may still postdate the actual import.
        with connection() as db:
            db.execute("UPDATE financial_profiles SET profile_json=json_set(profile_json, "
                       "'$.smart_vault_snapshot.synced_at', '2025-01-01T00:00:00Z', "
                       "'$.smart_vault_snapshot.as_of', '2025-01-02T00:00:00Z')")
        self.assertEqual(self.client.get("/api/profile").json()["smart_vault_snapshot"]["as_of"], "")

    def test_unsupported_currency_and_malformed_totals_leave_profile_unchanged(self) -> None:
        before = read_profile(self.scope)
        for patch_data in ({"currency": "EUR"}, *({"totals": {"liquidCash": value}}
                                               for value in ("bad", False, -1, float("nan"), float("inf")))):
            snap = {"snapshotId": "demo", **patch_data}
            with patch("app.routes.product.fetch_financial_snapshot", new=AsyncMock(return_value=snap)):
                self.assertEqual(self.client.post("/api/profile/sync-smart-vault", json={}).status_code, 502)
            self.assertEqual(read_profile(self.scope), before)
