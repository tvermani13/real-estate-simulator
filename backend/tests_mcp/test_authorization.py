"""OAuth exercises use opaque synthetic subjects and no application account database."""

import json
import re
import secrets
import unittest
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

from starlette.testclient import TestClient

from app.core.scope import Scope
from app.mcp.authorization import (
    ACCESS_TTL, BUDGET, CODE_TTL, GRANT_TTL, MARKET, SCAN, SCOPES, PERMISSIONS, Authority, Denied, Registration, s256,
)
from app.mcp.oauth import issuer_routes
from app.mcp.server import create_app

ORIGIN = "http://127.0.0.1:8765"
REG = Registration(ORIGIN, ORIGIN + "/mcp", "demo", "https://client.invalid/callback")
A = Scope.platform("ws_" + "a" * 20, "usr_" + "1" * 22)
B = Scope.platform(A.workspace_id, "usr_" + "2" * 22)
C = Scope.platform("ws_" + "b" * 20, A.owner_sub)
LEGACY = Scope.legacy("synthetic-legacy")
HEADERS = {"Accept": "application/json, text/event-stream"}


class OAuthTests(unittest.TestCase):
    def setUp(self):
        self.now = 10
        self.owner = A
        self.active = {A, B, C, LEGACY}
        self.auth = Authority(REG, self.active.__contains__, clock=lambda: self.now, limit=2)
        # Unit tests share one origin. Browser integration tests and smoke use two listeners.
        combined = create_app(authority=self.auth)
        combined.routes.extend(issuer_routes(self.auth, lambda _: self.owner))
        self.client = self.enterContext(TestClient(
            combined,
            base_url=ORIGIN, follow_redirects=False, headers=HEADERS,
        ))
        self.verifier = secrets.token_urlsafe(48)
        self.params = {
            "response_type": "code", "client_id": REG.client_id, "resource": REG.resource,
            "redirect_uri": REG.redirect_uri, "scope": MARKET, "code_challenge_method": "S256",
            "code_challenge": s256(self.verifier), "state": secrets.token_urlsafe(24),
        }

    def begin(self):
        response = self.client.get("/authorize", params=self.params)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["Referrer-Policy"], "strict-origin")
        self.assertTrue(response.headers["Content-Security-Policy"].endswith(
            "form-action 'self' https://client.invalid"
        ))
        return re.search(r'name="nonce" value="([^"]+)"', response.text)[1]

    def decide(self, nonce, decision="allow", origin=ORIGIN):
        return self.client.post("/authorize", data={"nonce": nonce, "decision": decision}, headers={"Origin": origin})

    def exchange_params(self):
        redirect = self.decide(self.begin())
        self.assertEqual(redirect.status_code, 303)
        url = urlsplit(redirect.headers["location"])
        self.assertEqual(url._replace(query="").geturl(), REG.redirect_uri)
        query = parse_qs(url.query)
        self.assertEqual(query["state"], [self.params["state"]])
        self.assertEqual(query["iss"], [REG.issuer])
        return {
            "grant_type": "authorization_code", "client_id": REG.client_id,
            "redirect_uri": REG.redirect_uri, "resource": REG.resource,
            "code_verifier": self.verifier, "code": query["code"][0],
        }

    def issue(self):
        result = self.client.post("/token", data=self.exchange_params())
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers["cache-control"], "no-store")
        return result.json()

    def call(self, access, name="hearthline_get_status", **headers):
        return self.client.post("/mcp", headers={"Authorization": f"Bearer {access}", **headers}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": {}},
        })

    def refresh(self, tokens, **changes):
        return self.client.post("/token", data={
            "grant_type": "refresh_token", "client_id": REG.client_id, "resource": REG.resource,
            "refresh_token": tokens["refresh_token"], **changes,
        })

    def test_discovery_and_authorization_on_each_operation(self):
        response = self.client.post("/mcp", json={}, headers={"Cookie": "res_session=ignored"})
        self.assertEqual(response.status_code, 401)
        self.assertIn("oauth-protected-resource", response.headers["www-authenticate"])
        resource = self.client.get("/.well-known/oauth-protected-resource/mcp").json()
        self.assertEqual(resource["resource"], REG.resource)
        metadata = self.client.get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(metadata["code_challenge_methods_supported"], ["S256"])
        self.assertIs(metadata["authorization_response_iss_parameter_supported"], True)
        tokens = self.issue()
        access = tokens["access_token"]
        self.assertEqual(self.call(access, **{"X-Platform-Context": "invalid"}).status_code, 401)
        invalid = self.call(tokens["refresh_token"])
        self.assertEqual(invalid.status_code, 401)
        self.assertIn('error="invalid_token"', invalid.headers["www-authenticate"])
        self.assertIn('error_description="Reconnect Hearthline to continue."', invalid.headers["www-authenticate"])
        denied = self.call(access, "hearthline_preview_scan").json()["result"]
        self.assertTrue(denied["isError"])
        challenge, = denied["_meta"]["mcp/www_authenticate"]
        self.assertIn('error="insufficient_scope"', challenge)
        self.assertIn('error_description="Approve the required Hearthline permissions to continue."', challenge)
        self.assertIn(f'scope="{BUDGET} {SCAN}"', challenge)
        self.assertIn(f'resource_metadata="{ORIGIN}/.well-known/oauth-protected-resource"', challenge)
        self.assertNotIn(access, challenge)
        result = self.call(access).json()["result"]["structuredContent"]
        self.assertIs(result["personalized_access"], False)
        self.assertEqual(self.auth.authorize(access), A)
        self.active.remove(A)
        self.assertEqual(self.call(access).status_code, 401)
        self.active.add(A)
        self.assertEqual(self.call(access).status_code, 401)
        self.assertEqual(self.refresh(tokens).status_code, 400)

    def test_pending_consent_and_code_do_not_survive_issuer_change(self):
        nonce = self.begin()
        self.auth.registration = replace(REG, issuer="https://other.invalid")
        self.assertEqual(self.decide(nonce).status_code, 400)
        self.auth.registration = REG
        params = self.exchange_params()
        self.auth.registration = replace(REG, issuer="https://other.invalid")
        self.assertEqual(self.client.post("/token", data=params).status_code, 400)

    def test_exact_registration_rejects_substitutions_and_unknown_fields(self):
        for key, value in (
            ("redirect_uri", REG.redirect_uri + "/extra"), ("resource", REG.resource + "/"),
            ("client_id", "other"), ("scope", "hearthline.searches:write"), ("code_challenge_method", "plain"),
            ("code_challenge", "short"), ("state", ""), ("owner_sub", B.owner_sub),
        ):
            res = self.client.get("/authorize", params={**self.params, key: value})
            self.assertEqual(res.status_code, 400, key)
            self.assertNotIn("location", res.headers)
        self.assertEqual(self.client.get("/authorize", params=[*self.params.items(), ("scope", MARKET)]).status_code, 400)

    def test_consent_denial_expiry_origin_and_owner_changes(self):
        nonce = self.begin()
        self.assertEqual(self.decide(nonce, origin="https://third.invalid").status_code, 400)
        self.assertEqual(self.decide(nonce, origin="null").status_code, 400)
        self.assertEqual(self.client.post("/authorize", data={
            "nonce": nonce, "decision": "allow",
        }).status_code, 400)
        deny = self.decide(nonce, "deny")
        self.assertIn("error=access_denied", deny.headers["location"])
        self.assertEqual(parse_qs(urlsplit(deny.headers["location"]).query)["iss"], [REG.issuer])
        self.assertEqual(self.decide(nonce).status_code, 400)
        for other in (B, C, LEGACY):
            self.owner = A
            nonce = self.begin()
            self.owner = other
            self.assertEqual(self.decide(nonce).status_code, 400)
        nonce = self.begin()
        self.now += 301
        self.assertEqual(self.decide(nonce).status_code, 400)

    def test_codes_are_short_lived_single_use_and_bound_to_pkce_client_resource_and_callback(self):
        for key in ("client_id", "resource", "redirect_uri", "code_verifier", "code"):
            params = self.exchange_params()
            self.assertEqual(self.client.post("/token", data={**params, key: "x" * 48}).status_code, 400)
        params = self.exchange_params()
        self.now += CODE_TTL
        self.assertEqual(self.client.post("/token", data=params).status_code, 400)
        params = self.exchange_params()
        self.assertEqual(self.client.post("/token", data=params).status_code, 200)
        self.assertEqual(self.client.post("/token", data=params).status_code, 400)

    def test_token_endpoint_requires_unambiguous_form_only(self):
        params = self.exchange_params()
        self.assertEqual(self.client.post("/token?scope=extra", data=params).status_code, 400)
        types = [("content-type", "application/x-www-form-urlencoded")] * 2
        self.assertEqual(self.client.post("/token", data=params, headers=types).status_code, 400)
        self.assertEqual(self.client.post("/token", data=params).status_code, 200)

    def test_expiry_rotation_replay_and_revocation(self):
        first = self.issue()
        self.assertEqual(first["expires_in"], 300)
        self.now += ACCESS_TTL
        self.assertEqual(self.call(first["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(first, scope=BUDGET).status_code, 400)
        self.assertEqual(self.refresh(first, resource="https://other.invalid").status_code, 400)
        second = self.refresh(first).json()
        self.assertEqual(self.call(second["access_token"]).status_code, 200)
        self.assertEqual(self.refresh(first).status_code, 400)
        self.assertEqual(self.call(second["access_token"]).status_code, 401)
        third = self.issue()
        self.client.post("/revoke", data={"client_id": REG.client_id, "token": third["access_token"]})
        self.assertEqual(self.refresh(third).status_code, 400)
        self.assertEqual(self.call(third["access_token"]).status_code, 401)
        fourth = self.issue()
        self.now += GRANT_TTL
        self.assertEqual(self.refresh(fourth).status_code, 400)

    def test_binding_quota_and_consent_are_per_owner(self):
        self.params["scope"] = f"{BUDGET} {SCAN}"
        keys = {}
        for self.owner in (A, B, C, LEGACY):
            key = self.issue()["access_token"]
            keys[self.owner] = key
            self.assertEqual(self.auth.authorize(key), self.owner)
            self.assertFalse(self.call(key, "hearthline_preview_scan").json()["result"]["isError"])
        self.auth.revoke_owner(B)
        self.assertEqual(self.call(keys[B]).status_code, 401)
        for owner in (A, C, LEGACY):
            self.assertEqual(self.auth.authorize(keys[owner]), owner)
        self.call(keys[A], "hearthline_preview_scan")
        self.owner = A
        fresh = self.issue()["access_token"]
        self.assertIn("limit", self.call(fresh, "hearthline_preview_scan").text)
        self.now += 60
        self.assertFalse(self.call(fresh, "hearthline_preview_scan").json()["result"]["isError"])
        for changed in ({"issuer": "https://other.invalid"}, {"resource": ORIGIN + "/other"}, {"client_id": "other"}):
            self.auth.registration = replace(REG, **changed)
            with self.assertRaises(Denied):
                self.auth.authorize(fresh)

    def extended(self, token, name, args):
        response = self.client.post("/mcp", headers={"Authorization": f"Bearer {token}"}, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args},
        })
        self.assertEqual(response.status_code, 200)
        return response.json()["result"]

    def test_protected_catalog_only_exposes_synthetic_projections(self):
        self.params["scope"] = " ".join(sorted(SCOPES))
        self.auth.limit = 60
        access = self.issue()["access_token"]
        marker = "private@example.invalid"
        for name in PERMISSIONS:
            allowed = self.extended(access, name, {})
            self.assertFalse(allowed.get("isError"), name)
            self.assertEqual(allowed["structuredContent"]["profile_source"], "synthetic")
            self.assertEqual(json.loads(allowed["content"][0]["text"]), allowed["structuredContent"])
            wire = json.dumps(allowed)
            for key in ("snapshot", "liquid_cash", "taxable_investments", "notification_email",
                        "net_worth", "access_token", "owner_sub", A.owner_sub, access):
                self.assertNotIn(key, wire)
            denied = self.extended(access, name, {"owner_sub": marker})
            self.assertTrue(denied.get("isError"), name)
            self.assertNotIn(marker, json.dumps(denied))
        for name, args in [
            ("hearthline_get_matches", {"search_id": "guessed"}),
            ("hearthline_compare_markets", {"markets": ["Stamford, CT"] * 2}),
            ("hearthline_compare_markets", {"max_price": "450000"}),
            ("hearthline_analyze_property", {"listing_id": marker}),
        ]:
            denied = self.extended(access, name, args)
            self.assertTrue(denied.get("isError"))
            self.assertNotIn(marker, json.dumps(denied))

    def test_comparison_separates_missing_dues_and_benchmarks_only_eligible_condos(self):
        self.params["scope"] = " ".join(sorted(SCOPES))
        self.auth.limit = 5
        access = self.issue()["access_token"]
        inputs = {"markets": ["Stamford, CT", "Norwalk, CT"], "max_price": 450000, "max_hoa_monthly": 400}
        data = self.extended(access, "hearthline_compare_markets", inputs)["structuredContent"]
        self.assertEqual(len(data["coverage"]), 2)
        self.assertEqual([r["listing_id"] for r in data["ranked"]], ["demo-2", "demo-1"])
        self.assertEqual(data["excluded"], 1)
        self.assertIsNone(data["missing_dues"][0]["monthly_cost"])
        compare = self.extended(access, "hearthline_compare_acquisitions", {})["structuredContent"]
        self.assertEqual(len(compare["best_three"]), 3)
        self.assertEqual(compare["benchmark"]["listing_id"], "demo-4")
        self.assertGreater(compare["comparison"]["incremental_cash"], 0)
        self.assertEqual(compare["two_family_review"][0]["missing"],
                         ["legal two-unit record", "tenant unit rent evidence"])
        self.assertEqual(compare["detached_watchlist"][0]["history"]["change_usd"], -15000)
        for condo in compare["best_three"]:
            self.assertEqual(condo["extra_cash_vs_benchmark"],
                             round(condo["cash_required"] - compare["benchmark"]["cash_required"], 2))
        empty = self.extended(access, "hearthline_compare_acquisitions", {"max_station_walk_minutes": 2})
        self.assertIsNone(empty["structuredContent"]["comparison"])
        self.assertTrue(empty["structuredContent"]["unresolved"])
