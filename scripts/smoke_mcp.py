"""Exercise the official MCP client over a temporary loopback HTTP listener."""

import asyncio
import json
import os
import re
import secrets
import socket
import sys
import tempfile
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import uvicorn
from starlette.applications import Starlette
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.scope import Scope
from app.mcp.authorization import Authority, PERMISSIONS, SCOPES, Registration, s256
from app.mcp.oauth import issuer_routes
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


async def doctor_oauth(binary: str, registration: Registration) -> None:
    """Check official client discovery before this test issues any credentials."""
    if any(urlsplit(url).hostname != HOST for url in (registration.resource, registration.issuer)):
        raise RuntimeError("Doctor checks require two local endpoints")
    process = await asyncio.create_subprocess_exec(
        binary, "doctor", "--json", "--mcp.oauth-discovery=auto",
        "--mcp.oauth-trusted-origin=" + registration.issuer,
        "--mcp.server-url=" + registration.resource, "--health.listen-addr=127.0.0.1:0",
        "--control-plane.api-key=env:EXAMPLE", "--control-plane.tunnel-id=tunnel_" + "2" * 32,
        env={"EXAMPLE": "synthetic-only"}, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(12):
            stdout, _ = await process.communicate()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    report = json.loads(stdout)
    checks = {c["id"]: c for c in report["checks"]}
    if process.returncode or report["result"] != "ok":
        raise RuntimeError("OAuth doctor failed")
    for name, code in (("mcp_server_reachable", 401), ("oauth_metadata", 200)):
        if checks[name]["status"] != "PASS" or f"HTTP {code} " not in checks[name]["summary"]:
            raise RuntimeError("OAuth doctor missed the protected resource or challenge")
    print("Official client confirmed a protected resource and automatic OAuth discovery")


TUNNEL_ID = "tunnel_" + "2" * 32


@asynccontextmanager
async def local_proxy(binary: str, url: str, listen: str = HOST + ":0"):
    """Run the official local queue and poller without any hosted credentials."""
    if listen.partition(":")[0] != HOST:
        raise ValueError("Expected a loopback listener")
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "ready.json"
        proxy = await asyncio.create_subprocess_exec(
            binary, "dev", "proxy", "--listen", listen, "--tunnel-id", TUNNEL_ID,
            "--mcp-server-url", url, "--duration", "25s",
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
            yield info["mcp_url"]
        finally:
            if proxy.returncode is None:
                proxy.terminate()
            try:
                await asyncio.wait_for(proxy.wait(), 4)
            except TimeoutError:
                proxy.kill()
                await proxy.wait()
    print("Local tunnel-client proxy passed and stopped")


async def tunnel_check(binary: str, url: str, access: str | None, reg: Registration | None) -> None:
    async with local_proxy(binary, url) as endpoint:
        if access:
            async with httpx.AsyncClient(trust_env=False) as client:
                await require_challenge(client, endpoint)
        await check(endpoint, access)
        if access and reg:
            await check(endpoint, access, reconnect=True)
            async with httpx.AsyncClient(trust_env=False) as client:
                revoked = await client.post(reg.issuer + "/revoke", data={
                    "client_id": reg.client_id, "token": access,
                })
                revoked.raise_for_status()
                blocked = await client.post(endpoint, json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "hearthline_get_status", "arguments": {}},
                }, headers={"Accept": "application/json, text/event-stream",
                            "Authorization": "Bearer " + access})
                if blocked.status_code != 401 or access in blocked.text:
                    raise RuntimeError("Proxy did not enforce revocation")
                print("Reconnected through proxy and verified revocation")


async def require_challenge(client, endpoint, token=None):
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    response = await client.post(endpoint, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {},
    }, headers=headers)
    match = re.search(r'resource_metadata="([^"]+)"', response.headers.get("www-authenticate", ""))
    if response.status_code != 401 or not match or (token and token in response.text):
        raise RuntimeError("Expected a redacted bearer challenge")
    return match[1]


async def consent_and_rotate(reg: Registration, *, cookies=None, upstream=None, scopes=SCOPES,
                             verify=True, sign_in=None) -> str:
    """Follow the pre-registered public client flow without printing codes, redirects or tokens."""
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(24)
    async with (
        httpx.AsyncClient(base_url=reg.issuer, trust_env=False, verify=verify) as client,
        httpx.AsyncClient(base_url=reg.issuer, trust_env=False, verify=verify, cookies=cookies) as browser,
    ):
        discovery = await require_challenge(client, reg.resource)
        url = urlsplit(reg.resource)
        origin = f"{url.scheme}://{url.netloc}"
        expected = origin + "/.well-known/oauth-protected-resource" + (url.path if upstream else "")
        if discovery != expected:
            raise RuntimeError("Unexpected resource metadata URL")
        resource = (await client.get(discovery)).json()
        if resource["authorization_servers"] != [reg.issuer]:
            raise RuntimeError("Unexpected authorization server")
        if not upstream and (await client.get(origin + "/authorize")).status_code != 404:
            raise RuntimeError("Issuer leaked onto the resource listener")
        if (await client.post("/mcp")).status_code != 404:
            raise RuntimeError("MCP leaked onto the issuer listener")
        metadata = (await client.get("/.well-known/oauth-authorization-server")).json()
        if (resource["resource"] != reg.resource or metadata["issuer"] != reg.issuer
                or metadata.get("authorization_response_iss_parameter_supported") is not True):
            raise RuntimeError("Discovery binding mismatch")
        common = {"client_id": reg.client_id, "resource": reg.resource}
        params = {
            **common, "response_type": "code", "redirect_uri": reg.redirect_uri, "state": state,
            "scope": " ".join(sorted(scopes)), "code_challenge_method": "S256", "code_challenge": s256(verifier),
        }
        if sign_in:
            params["ui_locales"] = "en-US en"
        if upstream:
            wrong = await browser.get("/authorize", params={**params, "resource": upstream})
            if wrong.status_code != 400:
                raise RuntimeError("Consent accepted the upstream URL")
        page = await browser.get("/authorize", params=params)
        if sign_in:
            page = await sign_in(browser, page)
        nonce = re.search(r'name="nonce" value="([^"]+)"', page.text)
        if not nonce:
            raise RuntimeError("Missing consent form")
        redirect = await browser.post("/authorize", headers={"Origin": reg.issuer},
                                      data={"nonce": nonce[1], "decision": "allow"})
        target = urlsplit(redirect.headers["location"])
        result = parse_qs(target.query)
        if (target._replace(query="").geturl() != reg.redirect_uri or result.get("state") != [state]
                or result.get("iss") != [reg.issuer]):
            raise RuntimeError("Consent redirect mismatch")

        async def exchange(data):
            if upstream:
                wrong = await client.post("/token", data={**data, "resource": upstream})
                if wrong.status_code != 400 or wrong.json() != {"error": "invalid_grant"}:
                    raise RuntimeError("Token endpoint accepted the upstream URL")
            response = await client.post("/token", data=data)
            if response.status_code != 200:
                raise RuntimeError("Token exchange failed")
            return response.json()

        first = await exchange({
            **common, "grant_type": "authorization_code", "code": result["code"][0],
            "redirect_uri": reg.redirect_uri, "code_verifier": verifier,
        })
        rotated = await exchange({
            **common, "grant_type": "refresh_token", "refresh_token": first["refresh_token"],
        })
        await require_challenge(client, reg.resource, first["access_token"])
        if rotated["refresh_token"] == first["refresh_token"]:
            raise RuntimeError("Token rotation failed")
        print("OAuth discovery, synthetic consent, PKCE and refresh passed")
        return rotated["access_token"]


@asynccontextmanager
async def listener(app, sock, *, certificate=None, private_key=None):
    config = uvicorn.Config(app, interface="asgi3", log_level="error", access_log=False, proxy_headers=False,
                            ssl_certfile=certificate, ssl_keyfile=private_key)
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                await task
                raise RuntimeError("Loopback listener failed to start")
            await asyncio.sleep(0.01)
        yield server
    finally:
        server.should_exit = True
        await task


async def exercise(protected: bool) -> None:
    async with asyncio.timeout(40), AsyncExitStack() as stack:
        resource = stack.enter_context(socket.socket())
        resource.bind((HOST, 0))
        url = f"http://{HOST}:{resource.getsockname()[1]}/mcp"
        authority = access = reg = None
        if protected:
            issuer = stack.enter_context(socket.socket())
            issuer.bind((HOST, 0))
            origin = f"http://{HOST}:{issuer.getsockname()[1]}"
            reg = Registration(origin, url, "synthetic", origin + "/test-callback")
            owner = Scope.legacy("synthetic-only")
            authority = Authority(reg, lambda subject: subject == owner)
            web = Starlette(routes=issuer_routes(authority, lambda _: owner))
            await stack.enter_async_context(listener(web, issuer))
        await stack.enter_async_context(listener(create_app(authority=authority), resource))
        binary = os.environ.get("HEARTHLINE_TEST_TUNNEL_CLIENT")
        if protected:
            if binary:
                await doctor_oauth(binary, reg)
            access = await consent_and_rotate(reg)
        await check(url, access)
        if binary:
            await tunnel_check(binary, url, access, reg)
            if not protected:
                await check(url, reconnect=True)


async def main() -> None:
    configure_logging()
    await exercise(False)
    await exercise(True)
    if {"app.core.config", "app.core.database", "app.main", "app.services.notifications"} & sys.modules.keys():
        raise RuntimeError("Synthetic adapter loaded application settings, database, web app or notifications")


if __name__ == "__main__":
    asyncio.run(main())
