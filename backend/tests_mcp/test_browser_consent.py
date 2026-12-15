"""Two independent HTTP applications, one event loop and disposable account data."""

import re
import secrets
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from platform_context import Verifier

from app.core import platform
from app.core.config import settings
from app.core.scope import Scope
from app.core.database import connection
from app.main import app
from app.mcp.authorization import Authority, BUDGET, Denied, MARKET, Registration, s256
from app.mcp.server import create_app
from app.services.mcp_consent import create_issuer
from app.services.mcp_grants import StoredAuthority
from app.services.mcp_reads import ScopedReads
from tests.test_platform_context import KEY, NOW, SUB_1, SUB_2, WS_A, WS_B, context

ISSUER = "https://issuer.invalid"
REG = Registration(ISSUER, "http://127.0.0.1:8765/mcp", "test-client", "https://client.invalid/return")
PLATFORM = Scope.platform(WS_A, SUB_1)


class BrowserConsentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        url = "http://127.0.0.1:9190/test"
        self.enterContext(patch.multiple(
            settings, database_path=str(Path(directory) / "synthetic.db"), rate_limit_enabled=False,
            registration_enabled=True, platform_context="on", platform_origin=ISSUER, platform_jwks_url=url,
        ))
        self.enterContext(patch.object(platform, "_verifier", (
            url, Verifier("hearthline", jwks=KEY.jwks(), now=lambda: NOW),
        )))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        account = await self.enterAsyncContext(httpx.AsyncClient(
            base_url=ISSUER, transport=httpx.ASGITransport(app=app),
        ))
        creation = await account.post("/api/auth/register", json={
            "name": "Example", "email": "demo@example.invalid", "password": secrets.token_hex(16),
        })
        self.assertEqual(creation.status_code, 201)
        self.legacy = Scope.legacy(creation.json()["user"]["id"])
        self.active = {self.legacy, PLATFORM, Scope.platform(WS_A, SUB_2), Scope.platform(WS_B, SUB_1)}
        self.time = 0
        self.authority = Authority(REG, self.active.__contains__, clock=lambda: self.time)
        self.issuer = await self.enterAsyncContext(httpx.AsyncClient(
            base_url=ISSUER, transport=httpx.ASGITransport(app=create_issuer(self.authority)),
            cookies=account.cookies,
        ))
        api = create_app(authority=self.authority)
        self.api = api
        self.resource = await self.enterAsyncContext(httpx.AsyncClient(
            base_url=REG.resource.removesuffix("/mcp"), transport=httpx.ASGITransport(app=api),
        ))
        self.account = account
        self.verifier = secrets.token_urlsafe(48)
        self.common = {"client_id": REG.client_id, "redirect_uri": REG.redirect_uri, "resource": REG.resource}
        self.params = {**self.common, "response_type": "code", "scope": MARKET, "state": "demo",
                       "code_challenge_method": "S256", "code_challenge": s256(self.verifier)}

    async def nonce(self, path="/authorize", headers=None):
        response = await self.issuer.get(path, params=self.params if path == "/authorize" else None,
                                         headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("demo@example.invalid", response.text)
        return re.search(r'name="nonce" value="([^"]+)"', response.text)[1]

    async def decide(self, nonce, path="/authorize", **headers):
        data = {"nonce": nonce}
        if path == "/authorize":
            data["decision"] = "allow"
        return await self.issuer.post(path, data=data, headers={"origin": ISSUER, **headers})

    async def issue(self, use_platform=False):
        def headers():
            return {"x-platform-context": context()} if use_platform else {}

        nonce = await self.nonce(headers=headers())
        redirect = await self.decide(nonce, **headers())
        self.assertEqual(redirect.status_code, 303)
        query = parse_qs(urlsplit(redirect.headers["location"]).query)
        response = await self.issuer.post("/token", data={
            **self.common, "grant_type": "authorization_code", "code_verifier": self.verifier,
            "code": query["code"][0],
        })
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def test_separate_issuer_and_resource_observe_durable_disconnect(self):
        secret = secrets.token_bytes(32)

        def independent():
            return StoredAuthority(REG, self.active.__contains__, connection, secret, restore_generation=lambda: 1)

        independent().initialize()
        self.issuer = await self.enterAsyncContext(httpx.AsyncClient(
            base_url=ISSUER, transport=httpx.ASGITransport(app=create_issuer(independent())),
            cookies=self.account.cookies,
        ))
        credentials = await self.issue()
        api = create_app(authority=independent())
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "hearthline_get_status", "arguments": {}}}
        headers = {"authorization": "Bearer " + credentials["access_token"],
                   "accept": "application/json, text/event-stream"}
        async with api.router.lifespan_context(api), httpx.AsyncClient(
            base_url=REG.resource.removesuffix("/mcp"), transport=httpx.ASGITransport(app=api),
        ) as resource:
            before = await resource.post("/mcp", headers=headers, json=request)
            self.assertEqual(before.status_code, 200)
            self.assertFalse(before.json()["result"]["structuredContent"]["personalized_access"])
            path = "/connections"
            nonce = await self.nonce(path)
            # Restart the issuer between rendering and submitting the disconnect form.
            self.issuer = await self.enterAsyncContext(httpx.AsyncClient(
                base_url=ISSUER, transport=httpx.ASGITransport(app=create_issuer(independent())),
                cookies=self.account.cookies,
            ))
            self.assertEqual((await self.decide(nonce, path)).status_code, 303)
            self.assertEqual((await resource.post("/mcp", headers=headers, json=request)).status_code, 401)
            with self.assertRaises(Denied):
                independent().authorize(credentials["access_token"])

    async def test_signed_context_is_decisive_even_with_valid_cookie(self):
        for header in ("", "invalid", context(aud="other")):
            response = await self.issuer.get("/authorize", params=self.params, headers={"x-platform-context": header})
            self.assertEqual(response.status_code, 400)
        for alternate in (context(sub=SUB_2), context(ws=WS_B)):
            nonce = await self.nonce(headers={"x-platform-context": context()})
            self.assertEqual((await self.decide(nonce, **{"x-platform-context": alternate})).status_code, 400)
        nonce = await self.nonce(headers={"x-platform-context": context()})
        self.assertEqual((await self.decide(nonce)).status_code, 400)
        keys = await self.issue(use_platform=True)
        self.assertEqual(self.authority.authorize(keys["access_token"]), PLATFORM)
        self.assertNotIn(self.legacy, self.authority.grants)

    async def test_session_cannot_authorize_tools_or_cross_the_issuer_boundary(self):
        async with self.api.router.lifespan_context(self.api):
            await self.check_boundaries()

    async def check_boundaries(self):
        self.assertEqual((await self.resource.get("/authorize")).status_code, 404)
        self.assertEqual((await self.resource.post("/token")).status_code, 404)
        self.assertEqual((await self.issuer.post("/mcp")).status_code, 404)
        cookie = self.issuer.cookies.get(settings.session_cookie_name)
        for header in ({"cookie": f"{settings.session_cookie_name}={cookie}"},
                       {"authorization": f"Bearer {cookie}"}, {"x-platform-context": context()}):
            self.assertEqual((await self.resource.post("/mcp", headers=header)).status_code, 401)
        for header in ({"host": "other.invalid"}, {"authorization": f"Bearer {cookie}"}):
            self.assertEqual((await self.issuer.get("/authorize", params=self.params, headers=header)).status_code, 400)
        nonce = await self.nonce()
        self.assertEqual((await self.account.post("/api/auth/logout")).status_code, 204)
        self.assertEqual((await self.decide(nonce)).status_code, 400)

    async def test_browser_to_scoped_read_and_revocation(self):
        self.params["scope"] = f"{MARKET} {BUDGET}"
        issued = await self.issue(use_platform=True)
        legacy = await self.issue()
        db = self.enterContext(connection())
        db.execute("PRAGMA query_only=ON")
        reads = ScopedReads(self.authority, db)
        operation = "hearthline_get_affordability"
        key = issued["access_token"]
        self.assertEqual((await reads.call(key, operation)).reason, "missing_profile")
        self.assertEqual((await reads.call(legacy["access_token"], operation)).reason, "unconfirmed_profile")

        def signed():
            return {"x-platform-context": context(), "origin": ISSUER}

        # Exercise the same save and calculation paths the profile UI uses.
        profile = (await self.account.get("/api/profile", headers=signed())).json()
        profile.update(annual_gross_income=91000, liquid_cash=60123, primary_hoa_monthly=319)
        save = await self.account.put("/api/profile?confirm_inputs=true", headers=signed(), json=profile)
        self.assertEqual(save.status_code, 200)
        primary = (await self.account.get("/api/affordability", headers=signed())).json()["primary"]
        result = await reads.call(key, operation)
        self.assertEqual(result.monthly_budget_usd, primary["monthly_payment_budget"])
        self.assertEqual(result.comfortable_min_usd, primary["comfortable_min"])
        self.assertEqual(result.comfortable_max_usd, primary["comfortable_max"])
        self.assertEqual(result.stretch_max_usd, primary["stretch_max"])
        for marker in ("60123", "91000", "liquid_cash", "net_worth", SUB_1, WS_A, key):
            self.assertNotIn(marker, result.model_dump_json())
        self.assertEqual((await reads.call(legacy["access_token"], operation)).reason, "unconfirmed_profile")

        nonce = await self.nonce("/connections", headers=signed())
        self.assertEqual((await self.decide(nonce, "/connections", **signed())).status_code, 303)
        with self.assertRaises(Denied):
            await reads.call(key, operation)
        async with self.api.router.lifespan_context(self.api):
            denied = await self.resource.post("/mcp", headers={"authorization": f"Bearer {key}"})
            self.assertEqual(denied.status_code, 401)
        self.assertEqual(self.authority.authorize(legacy["access_token"]), self.legacy)

    async def test_disconnect_bound_to_owner_origin_grant_and_deadline(self):
        path = "/connections"
        legacy = await self.issue()
        signed = await self.issue(use_platform=True)
        self.assertEqual(self.authority.authorize(legacy["access_token"]), self.legacy)
        page = await self.issuer.get(path)
        self.assertEqual(page.headers["referrer-policy"], "strict-origin")
        self.assertTrue(page.headers["content-security-policy"].endswith("form-action 'self'"))
        nonce = await self.nonce(path)
        self.assertEqual((await self.decide(nonce, path, origin="https://other.invalid")).status_code, 400)
        self.assertEqual((await self.decide(nonce, path, **{"x-platform-context": context()})).status_code, 400)
        newer = await self.issue()
        self.assertEqual((await self.decide(nonce, path)).status_code, 400)
        nonce = await self.nonce(path)
        self.time += 300
        self.assertEqual((await self.decide(nonce, path)).status_code, 400)
        nonce = await self.nonce(path)
        self.assertEqual((await self.decide(nonce, path)).status_code, 303)
        self.assertEqual((await self.decide(nonce, path)).status_code, 400)
        self.assertIn("No active", (await self.issuer.get(path)).text)
        self.assertIn(PLATFORM, self.authority.grants)
        self.assertNotIn(self.legacy, self.authority.grants)
        for credentials, status in ((newer, 400), (signed, 200)):
            result = await self.issuer.post("/token", data={
                "client_id": REG.client_id, "resource": REG.resource, "grant_type": "refresh_token",
                "refresh_token": credentials["refresh_token"],
            })
            self.assertEqual(result.status_code, status)
        with self.assertRaises(Denied):
            self.authority.authorize(newer["access_token"])
