"""Exercise the backend boundary with temporary SQLite records only."""

import secrets
from datetime import datetime
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from app.core.config import settings
from app.core.database import connection, init_database
from app.core.scope import Scope
from app.engine.affordability import calculate_affordability
from app.engine.property_matcher import analyze_property
from app.mcp.authorization import Authority, BUDGET, Denied, InsufficientScope, MARKET, Registration, SCOPES, SIMULATE, s256
from app.routes.product_models import FinancialProfile, PropertyListing, SearchCriteria
from app.services.mcp_reads import ResourceUnavailable, ScopedReads
from app.services.profile_provenance import save_examples, save_manual, save_snapshot

A = Scope.platform("ws_" + "a" * 20, "usr_" + "1" * 22)
B = Scope.platform(A.workspace_id, "usr_" + "2" * 22)
C = Scope.platform("ws_" + "b" * 20, A.owner_sub)
D = Scope.legacy("test-legacy")
REG = Registration("https://test.invalid", "https://test.invalid/mcp", "demo", "https://test.invalid/return")
NOW = "2026-01-02T10:00:00+00:00"
PRIVATE = "untrusted@example.invalid"


class DisclosureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "synthetic.db"
        self.enterContext(patch.object(settings, "database_path", str(path)))
        init_database()
        self.owners = (A, B, C, D)
        self.auth = Authority(REG, self.owners.__contains__)
        self.keys = {owner: self.issue(owner) for owner in self.owners}
        with connection() as db:
            db.execute("INSERT INTO users(id,name,email,password_hash,created_at) VALUES(?,?,?,?,?)",
                       (D.user_id, "Test", PRIVATE, "disabled", NOW))
        self.db = self.enterContext(connection())
        with self.assertRaises(ValueError):
            ScopedReads(self.auth, self.db)
        self.db.execute("PRAGMA query_only=ON")
        self.service = ScopedReads(self.auth, self.db)

    def issue(self, owner, scopes=SCOPES):
        verifier = secrets.token_urlsafe(48)
        base = {"client_id": REG.client_id, "redirect_uri": REG.redirect_uri, "resource": REG.resource}
        nonce = self.auth.begin(owner, {
            **base, "response_type": "code", "scope": " ".join(scopes), "state": "test",
            "code_challenge": s256(verifier), "code_challenge_method": "S256",
        })
        _, code = self.auth.consent(owner, nonce, True)
        return self.auth.exchange({**base, "code": code, "grant_type": "authorization_code",
                                   "code_verifier": verifier})["access_token"]

    def seed(self, owner, i=0):
        profile = FinancialProfile(annual_gross_income=99000 + 20000 * i, liquid_cash=101111 + i)
        save_manual(owner, FinancialProfile.model_validate(profile.model_dump()), confirm=True)
        search, match = str(uuid4()), str(uuid4())
        listing = PropertyListing(
            provider="demo", id=PRIVATE, address=PRIVATE, price=310000 + i, city="Example", state="CT",
            bedrooms=2, bathrooms=1, property_type="Condo", hoa_monthly=0, hoa_source="unknown",
        )
        result = analyze_property(listing, SearchCriteria(location="Example, CT"), profile)
        result.reasons = [PRIVATE]
        cols = ", ".join(owner.columns())
        placeholders = ", ".join("?" for _ in owner.columns())
        with connection() as db:
            db.execute(
                f"INSERT INTO saved_searches (id, {cols}, name, criteria_json, notification_email, "
                f"created_at, updated_at) VALUES (?, {placeholders}, ?, ?, ?, ?, ?)",
                (search, *owner.values(), PRIVATE, "{}", PRIVATE if owner == D else None, NOW, NOW),
            )
            db.execute(
                "INSERT INTO listing_matches (id, search_id, provider_listing_id, match_json, "
                "match_score, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (match, search, PRIVATE, result.model_dump_json(), 98, NOW, NOW),
            )
        return search, match, profile

    async def read(self, owner, op, key=None):
        value = await self.service.call(self.keys[owner], "hearthline_" + op, resource_id=key)
        wire = value.model_dump_json()
        for marker in (PRIVATE, self.keys[owner], "liquid_cash", "taxable_investments", "net_worth",
                       "101111", "snapshot", "notification_email", "owner_sub", "workspace_id"):
            self.assertNotIn(marker, wire)
        return value

    async def test_owner_workspace_legacy_and_guessed_ids(self):
        rows = {owner: self.seed(owner, i) for i, owner in enumerate(self.owners)}
        with self.assertLogs("hearthline.reads", level="INFO") as logs:
            for i, owner in enumerate(self.owners):
                search, match, profile = rows[owner]
                searches = await self.read(owner, "list_searches")
                self.assertEqual([str(r.search_id) for r in searches.items], [search])
                history = await self.read(owner, "get_matches", search)
                self.assertEqual(history.source, "historical")
                self.assertEqual(str(history.items[0].match_id), match)
                self.assertEqual(history.items[0].last_seen_at.isoformat(), NOW)
                self.assertFalse(history.items[0].active_confirmed)
                self.assertIsNone(history.items[0].cash_required_usd)
                detail = (await self.read(owner, "analyze_property", match)).items[0]
                self.assertEqual(detail.price_usd, 310000 + i)
                self.assertIsNone(detail.dues_usd)
                self.assertIsNone(detail.monthly_cost_usd)
                expected = calculate_affordability(profile).primary
                budget = await self.read(owner, "get_affordability")
                self.assertEqual(budget.comfortable_max_usd, expected.comfortable_max)
                self.assertEqual(budget.stretch_max_usd, expected.stretch_max)
                self.assertEqual(budget.monthly_budget_usd, expected.monthly_payment_budget)
                for other in (*[r for o, r in rows.items() if o != owner], (str(uuid4()), str(uuid4()))):
                    for op, key in zip(("get_matches", "analyze_property"), other):
                        with self.assertRaises(ResourceUnavailable):
                            await self.read(owner, op, key)
        for marker in (PRIVATE, *self.keys.values(), A.owner_sub, A.workspace_id, search, match):
            self.assertNotIn(marker, "".join(logs.output))

    async def test_absent_and_example_inputs_never_use_fallbacks(self):
        for expected in ("missing", "unconfirmed"):
            status = await self.read(A, "get_status")
            self.assertEqual(status.profile, expected)
            self.assertEqual(status.profile_source, expected)
            self.assertIsNone(status.oldest_input_recorded_at)
            for op in ("get_affordability", "preview_scan"):
                self.assertEqual((await self.read(A, op)).reason, expected + "_profile")
            save_examples(A)
        self.seed(A)
        status = await self.read(A, "get_status")
        self.assertIsNotNone(status.oldest_input_recorded_at)
        self.assertEqual(status.profile_source, "manual")
        self.assertIsNone(status.upstream_as_of)

    async def test_status_distinguishes_import_date_from_save_time(self):
        self.seed(A)
        def sync(date, cashflow):
            save_snapshot(A, {"snapshotId": PRIVATE, "asOf": date,
                              "totals": {"liquidCash": 73000, "monthlyTakeHomeIncome": 7000}},
                          apply_cashflow=cashflow, preserve_overrides=True)

        first = "2025-01-01T03:00:00Z"
        second = "2025-01-03T03:00:00Z"
        sync(first, True)
        sync(second, False)
        status = await self.read(A, "get_status")
        self.assertEqual(status.profile_source, "mixed")
        self.assertFalse(status.manual_overrides)
        self.assertEqual(status.upstream_as_of, datetime.fromisoformat(first))
        self.assertGreater(status.oldest_input_recorded_at, status.upstream_as_of)
        save_manual(A, FinancialProfile(monthly_take_home_income=6000), confirm=False)
        status = await self.read(A, "get_status")
        self.assertEqual(status.upstream_as_of, datetime.fromisoformat(second))
        self.assertTrue(status.manual_overrides)
        for invalid in ("", "not-a-time", "2999-01-01T00:00:00Z", "2025-02-02"):
            sync(invalid, False)
            self.assertIsNone((await self.read(A, "get_status")).upstream_as_of)

    async def test_market_scope_alone_cannot_read_saved_profile_status(self):
        self.seed(A)
        for scopes in ((MARKET,), (BUDGET,)):
            self.keys[A] = self.issue(A, scopes)
            with patch("app.services.mcp_reads._read") as lookup, self.assertRaises(InsufficientScope):
                await self.read(A, "get_status")
            lookup.assert_not_called()
        self.keys[A] = self.issue(A, (MARKET, BUDGET))
        self.assertEqual((await self.read(A, "get_status")).profile_source, "manual")

    async def test_inconsistent_stored_timestamps_never_establish_freshness(self):
        self.seed(A)
        save_snapshot(A, {"snapshotId": PRIVATE, "asOf": NOW, "totals": {"liquidCash": 77777}},
                      apply_cashflow=False, preserve_overrides=True)
        with connection() as db:
            db.execute("UPDATE financial_profiles SET profile_json=json_set(profile_json, "
                       "'$._provenance_v1.liquid_cash.upstream_as_of', '2999-01-02T00:00:00Z')")
        self.assertIsNone((await self.read(A, "get_status")).upstream_as_of)
        with connection() as db:
            db.execute("UPDATE financial_profiles SET profile_json=json_set(profile_json, "
                       "'$._provenance_v1.liquid_cash.at', '2999-01-02T00:00:00Z')")
        self.assertEqual((await self.read(A, "get_affordability")).reason, "unconfirmed_profile")

    async def test_preview_is_read_only_and_revocation_blocks_in_flight_results(self):
        _, match, _ = self.seed(A)
        before = list(self.db.iterdump())
        self.assertTrue((await self.read(A, "preview_scan")).items)
        self.assertEqual(before, list(self.db.iterdump()))
        with self.assertRaises(sqlite3.OperationalError):
            self.db.execute("UPDATE saved_searches SET last_scanned_at=NULL")

        async def revoked(*args):
            self.auth.revoke_owner(A)
            return []

        with patch("app.services.mcp_reads.preview_scan", revoked), self.assertRaises(Denied):
            await self.read(A, "preview_scan")
        with self.assertRaises(Denied):
            await self.read(A, "get_status")
        self.keys[A] = self.issue(A, (SIMULATE, BUDGET))
        with self.assertRaises(InsufficientScope):
            await self.read(A, "analyze_property", match)

    async def test_scoped_sdk_tools_keep_owners_isolated_over_streamable_http(self):
        import json
        import httpx
        from contextlib import closing
        from app.services.mcp_rehearsal import create_rehearsal

        missing, unconfirmed = Scope.platform(A.workspace_id, "usr_" + "3"*22), Scope.platform(A.workspace_id, "usr_" + "4"*22)
        self.auth.active_owner = {*self.owners, missing, unconfirmed}.__contains__
        save_examples(unconfirmed)
        self.keys.update({owner: self.issue(owner) for owner in (missing, unconfirmed)})
        rows = {owner: self.seed(owner, i) for i, owner in enumerate(self.owners)}
        with self.assertRaises(ValueError):
            create_rehearsal(self.auth, self.db)
        memory = self.enterContext(closing(sqlite3.connect(":memory:")))
        memory.row_factory = sqlite3.Row
        self.db.backup(memory)
        memory.execute("PRAGMA query_only=ON")
        before = list(memory.iterdump())
        app = create_rehearsal(self.auth, memory)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765",
            headers={"accept": "application/json, text/event-stream"},
        ) as client:

            async def rpc(owner, name=None, **arguments):
                payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                if name:
                    payload.update(method="tools/call", params={"name": "hearthline_" + name, "arguments": arguments})
                response = await client.post("/mcp", headers={"authorization": "Bearer " + self.keys[owner]}, json=payload)
                self.assertEqual(response.status_code, 200)
                for private in (PRIVATE, *self.keys.values(), A.owner_sub, A.workspace_id, "101111", "liquid_cash",
                                "notification_email", "snapshot", "net_worth"):
                    self.assertNotIn(private, response.text)
                result = response.json()["result"]
                if not name or result.get("isError"):
                    return result
                data = result["structuredContent"]
                self.assertEqual(json.loads(result["content"][0]["text"]), data)
                self.assertIs(data["personalized_access"], False)
                self.assertEqual((data["profile_source"], data["provider_mode"]), ("synthetic", "demo"))
                return data["result"]

            catalog = {t["name"]: t for t in (await rpc(A))["tools"]}
            self.assertEqual(len(catalog), 6)
            tools = catalog["hearthline_get_status"]
            self.assertEqual(set(tools["_meta"]["securitySchemes"][0]["scopes"]), {MARKET, BUDGET})
            for owner, (search, match, profile) in rows.items():
                self.assertEqual((await rpc(owner, "get_status"))["profile"], "ready")
                budget = await rpc(owner, "get_affordability")
                self.assertEqual(budget["comfortable_max_usd"], calculate_affordability(profile).primary.comfortable_max)
                self.assertEqual((await rpc(owner, "list_searches"))["items"][0]["search_id"], search)
                history = await rpc(owner, "get_matches", search_id=search)
                self.assertEqual(history["items"][0]["match_id"], match)
                self.assertFalse(history["items"][0]["active_confirmed"])
                self.assertEqual((await rpc(owner, "preview_scan"))["source"], "demo")
                detail = await rpc(owner, "analyze_property", match_id=match)
                self.assertIsNone(detail["items"][0]["monthly_cost_usd"])
                unavailable = await rpc(owner, "get_matches", search_id=str(uuid4()))
                self.assertTrue(unavailable["isError"])
                for other in set(rows) - {owner}:
                    self.assertEqual(await rpc(owner, "get_matches", search_id=rows[other][0]), unavailable)
                    self.assertEqual(await rpc(owner, "analyze_property", match_id=rows[other][1]), unavailable)
                self.assertTrue((await rpc(owner, "get_status", owner_sub=PRIVATE))["isError"])
            for owner, state in ((missing, "missing"), (unconfirmed, "unconfirmed")):
                self.assertEqual((await rpc(owner, "get_status"))["profile"], state)
                for tool in ("get_affordability", "preview_scan"):
                    self.assertEqual(await rpc(owner, tool), {"reason": state + "_profile"})
            self.keys[A] = self.issue(A, (MARKET,))
            self.assertIn("mcp/www_authenticate", (await rpc(A, "get_status"))["_meta"])
            self.assertEqual(before, list(memory.iterdump()))
