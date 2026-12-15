"""Exercise the official MCP client over a temporary loopback HTTP listener."""

import asyncio
import json
import os
import re
import secrets
import socket
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.scope import Scope
from app.mcp.authorization import Authority, PERMISSIONS, SCOPES, Registration, s256
from app.mcp.server import HOST, configure_logging, create_app


async def check(url: str, access: str | None = None, *, reconnect: bool = False) -> None:
    expected = set(PERMISSIONS) if access else {"hearthline_get_status", "hearthline_get_affordability", "hearthline_preview_scan"}
    async with httpx.AsyncClient(trust_env=False) as http:
        if access:
            http.headers["Authorization"] = f"Bearer {access}"
        async with streamable_http_client(url, http_client=http) as (reader, writer, _):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                catalog = await client.list_tools()
                if {tool.name for tool in catalog.tools} != expected:
                    raise RuntimeError("Unexpected MCP tool catalog")
                # Two full passes already spent 26 of the 30 calls allowed per owner.
                operations = ["hearthline_get_status"] if reconnect else sorted(expected)
                for name in operations:
                    response = await client.call_tool(name, {})
                    result = response.structuredContent or {}
                    if response.isError or result.get("profile_source") != "synthetic" or result.get("provider_mode") != "demo":
                        raise RuntimeError(f"Unexpected result for {name}")
                    print(f"{name} passed")


async def tunnel_check(binary: str, url: str, access: str | None) -> None:
    """Run the official local queue and poller without any hosted credentials."""
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "ready.json"
        proxy = await asyncio.create_subprocess_exec(
            binary, "dev", "proxy", "--mcp-server-url", url, "--duration", "25s",
            "--health-listen-addr", "127.0.0.1:0", "--url-file", str(path),
            env={"HOME": directory}, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            while not path.exists() or not path.stat().st_size:
                if proxy.returncode is not None:
                    raise RuntimeError("Local tunnel proxy failed to start")
                await asyncio.sleep(0.05)
            info = json.loads(path.read_text())
            for key in ("health_url", "mcp_url"):
                parsed = urlsplit(info[key])
                if parsed.hostname != HOST or parsed.scheme != "http":
                    raise RuntimeError("Test proxy must stay on loopback")
            async with httpx.AsyncClient(trust_env=False) as client:
                ready = await client.get(info["health_url"])
                ready.raise_for_status()
            await check(info["mcp_url"], access)
        finally:
            if proxy.returncode is None:
                proxy.terminate()
            try:
                await asyncio.wait_for(proxy.wait(), 4)
            except TimeoutError:
                proxy.kill()
                await proxy.wait()
    print("Local tunnel-client proxy passed and stopped")


async def consent_and_rotate(reg: Registration) -> str:
    """Follow the pre-registered public client flow without printing codes, redirects or tokens."""
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(24)
    async with httpx.AsyncClient(base_url=reg.issuer, trust_env=False, follow_redirects=False) as client:
        challenge = await client.post("/mcp", json={})
        if challenge.status_code != 401 or "resource_metadata" not in challenge.headers["www-authenticate"]:
            raise RuntimeError("Missing bearer challenge")
        resource = (await client.get("/.well-known/oauth-protected-resource")).json()
        metadata = (await client.get("/.well-known/oauth-authorization-server")).json()
        if resource["resource"] != reg.resource or metadata["issuer"] != reg.issuer:
            raise RuntimeError("Discovery binding mismatch")
        common = {"client_id": reg.client_id, "resource": reg.resource}
        page = await client.get("/authorize", params={
            **common, "response_type": "code", "redirect_uri": reg.redirect_uri, "state": state,
            "scope": " ".join(sorted(SCOPES)), "code_challenge_method": "S256", "code_challenge": s256(verifier),
        })
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text)
        if not nonce:
            raise RuntimeError("Missing consent form")
        redirect = await client.post("/authorize", headers={"Origin": reg.issuer},
                                     data={"nonce": nonce[1], "decision": "allow"})
        target = urlsplit(redirect.headers["location"])
        result = parse_qs(target.query)
        if target._replace(query="").geturl() != reg.redirect_uri or result.get("state") != [state]:
            raise RuntimeError("Consent redirect mismatch")
        first = (await client.post("/token", data={
            **common, "grant_type": "authorization_code", "code": result["code"][0],
            "redirect_uri": reg.redirect_uri, "code_verifier": verifier,
        })).json()
        rotated = (await client.post("/token", data={
            **common, "grant_type": "refresh_token", "refresh_token": first["refresh_token"],
        })).json()
        stale = await client.post("/mcp", headers={"Authorization": "Bearer " + first["access_token"]})
        if stale.status_code != 401 or rotated["refresh_token"] == first["refresh_token"]:
            raise RuntimeError("Token rotation failed")
        print("OAuth discovery, synthetic consent, PKCE and refresh passed")
        return rotated["access_token"]


async def exercise(protected: bool) -> None:
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        origin = f"http://{HOST}:{sock.getsockname()[1]}"
        reg = Registration(origin, origin + "/mcp", "synthetic", origin + "/test-callback")
        owner = Scope.legacy("synthetic-only")
        authority = Authority(reg, lambda subject: subject == owner) if protected else None
        app = create_app(authority=authority, browser_owner=lambda _: owner)
        config = uvicorn.Config(app, log_level="error", access_log=False, proxy_headers=False)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Local MCP startup failed")
                    await asyncio.sleep(0.01)
                access = await consent_and_rotate(reg) if protected else None
                url = reg.resource
                await check(url, access)
                if binary := os.environ.get("HEARTHLINE_TEST_TUNNEL_CLIENT"):
                    await tunnel_check(binary, url, access)
                    # The adapter must survive disconnecting the tunnel.
                    await check(url, access, reconnect=True)
        finally:
            server.should_exit = True
            await task

async def main() -> None:
    configure_logging()
    await exercise(False)
    await exercise(True)
    if {"app.core.config", "app.core.database", "app.main", "app.services.notifications"} & sys.modules.keys():
        raise RuntimeError("Synthetic adapter loaded application settings, database, web app or notifications")


if __name__ == "__main__":
    asyncio.run(main())
