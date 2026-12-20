"""Signed-out OAuth admission for the short-lived synthetic staging process."""

import re
import secrets
import unittest
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import httpx

from app.mcp.authorization import MARKET, Registration, digest, s256
from app.services.mcp_pilot import LOGIN, SESSION, Pilot


REG = Registration("https://issuer.invalid", "https://proxy.invalid/v1/mcp/demo",
                   "test-client", "https://client.invalid/callback")
ORIGIN = {"origin": REG.issuer}


class PilotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 0
        self.code = secrets.token_urlsafe(32)
        self.pilot = Pilot(REG, digest(self.code), clock=lambda: self.now)
        self.client = await self.browser()
        self.verifier = secrets.token_urlsafe(48)
        self.params = {
            "response_type": "code", "client_id": REG.client_id, "resource": REG.resource,
            "redirect_uri": REG.redirect_uri, "scope": MARKET, "state": secrets.token_urlsafe(24),
            "code_challenge": s256(self.verifier), "code_challenge_method": "S256",
        }

    async def browser(self):
        return await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.pilot.issuer), base_url=REG.issuer, trust_env=False,
        ))

    async def prompt(self, client):
        page = await client.get("/authorize", params=self.params)
        self.assertEqual(page.status_code, 200)
        self.assertIn('action="/signin"', page.text)
        self.assertNotIn(self.code, page.text)
        self.assertNotIn(self.params["state"], page.text)
        self.assertEqual(page.headers["cache-control"], "no-store")
        cookie = page.headers["set-cookie"]
        for flag in (LOGIN, "Secure", "HttpOnly", "SameSite=lax", "Path=/"):
            self.assertIn(flag, cookie)
        return {"nonce": re.search(r'name="nonce" value="([^"]+)"', page.text)[1], "code": self.code}

    async def test_pilot_access_lifetime_rotation_and_hard_stop(self):
        fields = await self.prompt(self.client)
        login = await self.client.post("/signin", headers=ORIGIN, data=fields)
        consent = await self.client.get(login.headers["location"])
        nonce = re.search(r'name="nonce" value="([^"]+)"', consent.text)[1]
        reply = await self.client.post("/authorize", headers=ORIGIN, data={"nonce": nonce, "decision": "allow"})
        code = parse_qs(urlsplit(reply.headers["location"]).query)["code"][0]
        client = await self.browser()  # No browser cookies at the token endpoint.
        binding = {"client_id": REG.client_id, "resource": REG.resource}
        issued = await client.post("/token", data={
            **binding, "grant_type": "authorization_code", "code": code,
            "redirect_uri": REG.redirect_uri, "code_verifier": self.verifier,
        })
        first = issued.json()
        self.assertEqual(first["expires_in"], 600)

        async def refresh(token):
            return await client.post("/token", data={
                **binding, "grant_type": "refresh_token", "refresh_token": token,
            })

        self.now = 300
        second = (await refresh(first["refresh_token"])).json()
        self.assertEqual(second["expires_in"], 600)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.pilot.resource), trust_env=False,
        ) as resource:
            async def rejected(token):
                response = await resource.post("http://127.0.0.1:8765/mcp", headers={
                    "Authorization": "Bearer " + token,
                })
                self.assertEqual(response.status_code, 401)

            await rejected(first["access_token"])
            self.now = 900
            await rejected(second["access_token"])
            self.now = 1700
            last = (await refresh(second["refresh_token"])).json()
            self.assertEqual(last["expires_in"], 100)
            self.now = 1800
            await rejected(last["access_token"])
            self.assertEqual((await refresh(last["refresh_token"])).status_code, 400)

    async def test_discovery_matches_the_advertised_tunnel_path_only(self):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.pilot.resource), trust_env=False,
        ) as client:
            challenge = await client.post("http://127.0.0.1:8765/mcp")
            path = "https://proxy.invalid/.well-known/oauth-protected-resource/v1/mcp/"
            self.assertEqual(challenge.status_code, 401)
            self.assertIn(f'resource_metadata="{path}demo"', challenge.headers["www-authenticate"])
            response = await client.get(path + "demo")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["resource"], REG.resource)
            self.assertEqual(response.json()["authorization_servers"], [REG.issuer])
            self.assertEqual((await client.get(path + "other")).status_code, 404)

    async def test_locale_hint_is_ignored_without_relaxing_parameter_checks(self):
        for extra in ({"ui_locales": ["en", "fr"]}, {"other": "en"}):
            response = await self.client.get("/authorize", params={**self.params, **extra})
            self.assertEqual(response.status_code, 400)
        self.params["ui_locales"] = "en-US en"
        fields = await self.prompt(self.client)
        signed_in = await self.client.post("/signin", headers=ORIGIN, data=fields)
        self.assertEqual(signed_in.status_code, 303)
        self.assertNotIn("ui_locales", signed_in.headers["location"])
        page = await self.client.get(signed_in.headers["location"])
        self.assertIn('value="allow"', page.text)

    async def test_invalid_registration_and_issuer_are_rejected_before_sign_in(self):
        for name, value in (("issuer", "http://127.0.0.1:8000"), ("redirect_uri", "http://127.0.0.1/cb")):
            with self.assertRaises(ValueError):
                Pilot(replace(REG, **{name: value}), digest(self.code))
        with self.assertRaises(ValueError):
            Pilot(REG, digest(self.code), seconds=1801)
        for key in ("client_id", "resource", "redirect_uri", "scope", "code_challenge_method"):
            response = await self.client.get("/authorize", params={**self.params, key: "wrong"})
            self.assertEqual(response.status_code, 400)
        for headers in ({"Host": "untrusted.invalid"}, {"authorization": "Bearer example"},
                        {"x-platform-context": "bad"}):
            page = await self.client.get("/authorize", params=self.params, headers=headers)
            self.assertEqual(page.status_code, 400)
        self.assertFalse(self.pilot.pending)
        self.assertEqual((await self.client.get("/mcp")).status_code, 404)

    async def test_sign_in_requires_same_browser_one_use_form_and_exact_origin(self):
        other = await self.browser()
        for browser, headers, change in (
            (self.client, {}, {}), (self.client, {"origin": "https://other.invalid"}, {}),
            (other, ORIGIN, {}), (self.client, ORIGIN, {"code": "wrong"}),
            (self.client, ORIGIN, {"return_url": "https://other.invalid"}),
        ):
            fields = await self.prompt(self.client)
            denied = await browser.post("/signin", headers=headers, data={**fields, **change})
            self.assertEqual(denied.status_code, 400)
            self.assertNotIn(self.code, denied.text)
            self.assertNotIn(SESSION, browser.cookies)
        replay = await self.prompt(self.client)
        await self.client.post("/signin", headers=ORIGIN, data={**replay, "code": "wrong"})
        self.assertEqual((await self.client.post("/signin", headers=ORIGIN, data=replay)).status_code, 400)
        self.assertNotIn(SESSION, self.client.cookies)

    async def test_login_and_nonce_expire_independently(self):
        fields = await self.prompt(self.client)
        self.now = 120
        self.assertEqual((await self.client.post("/signin", headers=ORIGIN, data=fields)).status_code, 400)
        self.now = 299
        fields = await self.prompt(self.client)
        self.now = 300
        self.assertEqual((await self.client.post("/signin", headers=ORIGIN, data=fields)).status_code, 400)
        self.assertEqual((await self.client.get("/authorize", params=self.params)).status_code, 400)

    async def test_login_resumes_only_the_original_request_and_does_not_grant_consent(self):
        other = await self.browser()
        copied = await self.prompt(other)
        fields = await self.prompt(self.client)
        login = await self.client.post("/signin", headers=ORIGIN, data=fields)
        self.assertEqual(login.status_code, 303)
        self.assertIn(SESSION, self.client.cookies)
        self.assertNotIn(LOGIN, self.client.cookies)
        self.assertEqual((await other.post("/signin", headers=ORIGIN, data=copied)).status_code, 400)
        self.assertEqual((await other.get("/connections")).status_code, 400)
        target = urlsplit(login.headers["location"])
        self.assertEqual((target.scheme, target.netloc, target.path), ("", "", "/authorize"))
        self.assertEqual(parse_qs(target.query), {key: [value] for key, value in self.params.items()})
        self.assertIn("No active", (await self.client.get("/connections")).text)
        page = await self.client.get(login.headers["location"])
        self.assertIn("at most 30 minutes", page.text)
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text)[1]
        reply = await self.client.post("/authorize", headers=ORIGIN, data={"nonce": nonce, "decision": "deny"})
        query = parse_qs(urlsplit(reply.headers["location"]).query)
        self.assertEqual(query["error"], ["access_denied"])
        self.assertNotIn("code", query)
        self.now = 1800
        self.assertEqual((await self.client.get("/connections")).status_code, 400)
