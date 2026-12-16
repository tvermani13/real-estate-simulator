"""Local-only proxy acceptance with two disposable accounts and a Unix socket."""

import asyncio
import re
import secrets
import socket
import sqlite3
import sys
import tempfile
from contextlib import AsyncExitStack, closing
from pathlib import Path
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.config import settings
from app.core.database import connection
from app.main import app
from app.mcp.authorization import BUDGET, MARKET, Registration
from app.mcp.server import HOST, configure_logging
from app.routes.product_models import SearchCriteria
from app.services.mcp_consent import create_issuer
from app.services.mcp_grants import StoredAuthority
from app.services.mcp_rehearsal import TOOLS, create_rehearsal
from smoke_mcp import TUNNEL_ID, consent_and_rotate, listener, local_proxy, require_challenge


async def account(origin, label):
    async with httpx.AsyncClient(base_url=origin, transport=httpx.ASGITransport(app=app),
                                 trust_env=False) as browser:
        signup = await browser.post("/api/auth/register", json={
            "name": label, "email": label + "@example.invalid", "password": secrets.token_hex(16),
        })
        signup.raise_for_status()
        profile = (await browser.get("/api/profile")).raise_for_status().json()
        profile.update(annual_gross_income=91000, liquid_cash=60123, primary_hoa_monthly=319)
        (await browser.put("/api/profile?confirm_inputs=true", json=profile)).raise_for_status()
        budget = (await browser.get("/api/affordability")).raise_for_status().json()["primary"]
        saved = await browser.post("/api/searches", json={
            "name": label, "notifications_enabled": False,
            "criteria": SearchCriteria(location="Stamford, CT", min_match_score=0).model_dump(),
        })
        search = saved.raise_for_status().json()["id"]
        scan = await browser.post(f"/api/searches/{search}/scan")
        if not scan.raise_for_status().json()["new_match_count"]:
            raise RuntimeError("Expected demo matches")
        return browser.cookies, budget, search


def copy_examples(memory):
    # Only read projections. Omit account credentials, sessions, alert destinations and grants.
    with connection() as db:
        for table, fields in (
            ("financial_profiles", "user_id,workspace_id,owner_sub,profile_json"),
            ("saved_searches", "id,user_id,workspace_id,owner_sub,last_scanned_at,updated_at"),
            ("listing_matches", "id,search_id,match_json,last_seen_at"),
        ):
            memory.execute(f"CREATE TABLE {table} ({fields})")
            placeholders = ",".join("?" for _ in fields.split(","))
            memory.executemany(f"INSERT INTO {table} VALUES ({placeholders})",
                               db.execute(f"SELECT {fields} FROM {table}"))
    memory.commit()
    memory.execute("PRAGMA query_only=ON")


async def check_incremental_consent(endpoint, token):
    # The proxy may rewrite a challenge header without rewriting the MCP result body.
    async with httpx.AsyncClient(trust_env=False) as client:
        discovery = await require_challenge(client, endpoint)
        response = await client.post(endpoint, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "hearthline_get_status", "arguments": {}},
        }, headers={"Accept": "application/json, text/event-stream", "Authorization": "Bearer " + token})
        result = response.json()["result"]
        if not result.get("isError") or result.get("structuredContent") or token in response.text:
            raise RuntimeError("Market-only token disclosed profile details")
        challenge, = result["_meta"]["mcp/www_authenticate"]
        if f'resource_metadata="{discovery}"' not in challenge:
            raise RuntimeError("Tool challenge and proxy discovery URLs differ")
        if ('error="insufficient_scope"' not in challenge or 'error_description="' not in challenge
                or f'scope="{BUDGET} {MARKET}"' not in challenge):
            raise RuntimeError("Missing incremental consent guidance")


async def check_reads(endpoint, token, budget, search, other):
    async with (
        httpx.AsyncClient(trust_env=False, headers={"Authorization": "Bearer " + token}) as http,
        streamable_http_client(endpoint, http_client=http) as (reader, writer, _),
        ClientSession(reader, writer) as client,
    ):
        await client.initialize()
        catalog = await client.list_tools()
        if {tool.name for tool in catalog.tools} != set(TOOLS):
            raise RuntimeError("Unexpected scoped tool catalog")

        async def read(name, **arguments):
            response = await client.call_tool("hearthline_" + name, arguments)
            data = response.structuredContent or {}
            if (response.isError or data.get("profile_source") != "synthetic"
                    or data.get("personalized_access") is not False or data.get("provider_mode") != "demo"):
                raise RuntimeError(f"Unlabeled or failed scoped operation {name}")
            if any(word in response.model_dump_json() for word in (
                "annual_gross_income", "liquid_cash", "example.invalid", "notification_email", token, other,
            )):
                raise RuntimeError("Private marker in response")
            return data["result"]

        status = await read("get_status")
        if (status["profile"] != "ready" or status["profile_source"] != "manual"
                or not status["oldest_input_recorded_at"] or status["upstream_as_of"] is not None):
            raise RuntimeError("Unexpected origins for a manually confirmed example")
        received = await read("get_affordability")
        for key, field in (("monthly_budget", "monthly_payment_budget"), ("comfortable_min", "comfortable_min"),
                           ("comfortable_max", "comfortable_max"), ("stretch_max", "stretch_max")):
            if received[key + "_usd"] != budget[field]:
                raise RuntimeError("Budget differed from the web calculation")
        searches = await read("list_searches")
        if [item["search_id"] for item in searches["items"]] != [search]:
            raise RuntimeError("Unexpected owner scope")
        denied = await client.call_tool("hearthline_get_matches", {"search_id": other})
        if not denied.isError or denied.structuredContent or denied.content[0].text != "Resource unavailable.":
            raise RuntimeError("Another account's search was not safely refused")
        historical = await read("get_matches", search_id=search)
        match = historical["items"][0]["match_id"]
        analyzed = await read("analyze_property", match_id=match)
        if analyzed["items"][0]["match_id"] != match or (await read("preview_scan"))["source"] != "demo":
            raise RuntimeError("Unexpected analysis or preview")


async def exercise(binary):
    configure_logging()
    async with asyncio.timeout(40), AsyncExitStack() as stack:
        # Short path for macOS AF_UNIX. TemporaryDirectory creates a fresh 0700 parent.
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp")))
        stack.enter_context(patch.multiple(
            settings, database_path=str(root / "synthetic.db"), environment="test", platform_context="off",
            registration_enabled=True, session_cookie_secure=False, rate_limit_enabled=False,
            property_provider="demo", rentcast_api_key=None, smtp_host=None, smart_vault_url=None,
            market_hub_url=None, fred_api_key=None,
        ))
        await stack.enter_async_context(app.router.lifespan_context(app))

        def reserve():
            sock = stack.enter_context(socket.socket())
            sock.bind((HOST, 0))
            return sock, f"{HOST}:{sock.getsockname()[1]}"

        issuer_socket, issuer = reserve()
        # Hold the nominal HTTP port without listening. Only the socket can reach the resource.
        _, nominal = reserve()
        upstream = "http://" + nominal + "/mcp"
        path = root / "resource.sock"
        resource = stack.enter_context(socket.socket(socket.AF_UNIX))
        resource.bind(str(path))
        path.chmod(0o600)
        origin = "http://" + issuer
        cookies, budget, search = await account(origin, "first")
        _, _, other = await account(origin, "second")
        memory = stack.enter_context(closing(sqlite3.connect(":memory:")))
        memory.row_factory = sqlite3.Row
        copy_examples(memory)
        before = memory.serialize()

        proxy_socket, listen = reserve()
        endpoint = f"http://{listen}/v1/mcp/{TUNNEL_ID}"
        registration = Registration(origin, endpoint, "synthetic", "https://client.invalid/return")

        def active(scope):
            with connection() as db:
                return db.execute("SELECT 1 FROM users WHERE id=?", (scope.user_id,)).fetchone() is not None

        key = secrets.token_bytes(32)

        def authority():
            return StoredAuthority(registration, active, connection, key, restore_generation=lambda: 1)

        grants = authority()
        grants.initialize()
        backend = create_rehearsal(authority(), memory)
        await stack.enter_async_context(listener(create_issuer(grants), issuer_socket))
        await stack.enter_async_context(listener(backend, resource))
        proxy_socket.close()
        async with local_proxy(binary, f"url={upstream},unix-socket={path}", listen) as advertised:
            if advertised != endpoint:
                raise RuntimeError("Unexpected proxy address")
            limited = await consent_and_rotate(registration, cookies=cookies, upstream=upstream, scopes={MARKET})
            await check_incremental_consent(endpoint, limited)
            token = await consent_and_rotate(registration, cookies=cookies, upstream=upstream)
            async with httpx.AsyncClient(trust_env=False) as client:
                await require_challenge(client, endpoint, limited)
            await check_reads(endpoint, token, budget, search, other)
            if before != memory.serialize():
                raise RuntimeError("Read-only fixtures changed")
            async with httpx.AsyncClient(base_url=origin, cookies=cookies, trust_env=False) as browser:
                page = await browser.get("/connections")
                nonce = re.search(r'name="nonce" value="([^"]+)"', page.text)
                if not nonce:
                    raise RuntimeError("Missing connection review")
                result = await browser.post("/connections", headers={"Origin": origin}, data={"nonce": nonce[1]})
                if result.status_code != 303:
                    raise RuntimeError("Disconnect failed")
            async with httpx.AsyncClient(trust_env=False) as client:
                await require_challenge(client, endpoint, token)
    print("Scoped proxy passed via Unix socket with six reads, owner isolation and disconnect")


if __name__ == "__main__":
    asyncio.run(exercise(sys.argv[1]))
