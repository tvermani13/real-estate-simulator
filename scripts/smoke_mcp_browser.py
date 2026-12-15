"""Interactive synthetic OAuth acceptance. Three ephemeral loopback origins only."""

import asyncio
from contextlib import AsyncExitStack
import secrets
import socket
from urllib.parse import urlencode

import httpx
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from app.core.scope import Scope
from app.mcp.authorization import Authority, BUDGET, MARKET, Registration, s256
from app.mcp.oauth import NO_STORE, issuer_routes
from app.mcp.server import HOST, configure_logging, create_app
from smoke_mcp import listener


async def run():
    configure_logging()
    async with asyncio.timeout(300), AsyncExitStack() as stack:
        def local():
            sock = stack.enter_context(socket.socket())
            sock.bind((HOST, 0))
            return sock, f"http://{HOST}:{sock.getsockname()[1]}"

        issuer_socket, issuer = local()
        resource_socket, resource = local()
        client_socket, client = local()
        reg = Registration(issuer, resource + "/mcp", "Hearthline local test", client + "/callback")
        subject = Scope.legacy("synthetic-only")
        auth = Authority(reg, lambda owner: owner == subject)
        pending = {}
        granted = None
        http = await stack.enter_async_context(httpx.AsyncClient(trust_env=False))
        common = {"client_id": reg.client_id, "resource": reg.resource}

        async def start(request):
            if request.headers.get("host") != client.split("//")[1] or granted:
                return HTMLResponse("Unavailable", status_code=400, headers=NO_STORE)
            state = secrets.token_urlsafe(24)
            verifier = secrets.token_urlsafe(48)
            pending.clear()
            pending[state] = verifier
            query = urlencode({**common, "redirect_uri": reg.redirect_uri, "response_type": "code",
                               "scope": MARKET + " " + BUDGET, "state": state,
                               "code_challenge_method": "S256", "code_challenge": s256(verifier)})
            return RedirectResponse(issuer + "/authorize?" + query, headers=NO_STORE)

        async def status(token):
            response = await http.post(reg.resource, headers={
                "Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream",
            }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "hearthline_get_status", "arguments": {}}})
            if response.status_code == 200:
                data = response.json()["result"]["structuredContent"]
                if data["profile_source"] != "synthetic" or data["personalized_access"] is not False:
                    raise RuntimeError("Unexpected disclosure")
            return response.status_code

        async def callback(request):
            nonlocal granted
            params = request.query_params
            verifier = pending.pop(params.get("state"), None)
            if (not verifier or params.get("iss") != issuer or len(params.multi_items()) != 3
                    or request.headers.get("host") != client.split("//")[1]):
                return HTMLResponse("Unexpected callback", status_code=400, headers=NO_STORE)
            if params.get("error") == "access_denied":
                return RedirectResponse("/declined", status_code=303, headers=NO_STORE)
            if not params.get("code"):
                return HTMLResponse("Missing code", status_code=400, headers=NO_STORE)
            reply = await http.post(issuer + "/token", data={
                **common, "grant_type": "authorization_code", "redirect_uri": reg.redirect_uri,
                "code": params["code"], "code_verifier": verifier,
            })
            if reply.status_code != 200:
                return HTMLResponse("Exchange failed", status_code=400, headers=NO_STORE)
            tokens = reply.json()
            rotated = await http.post(issuer + "/token", data={
                **common, "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
            })
            if rotated.status_code != 200 or await status(tokens["access_token"]) != 401:
                return HTMLResponse("Refresh failed", status_code=400, headers=NO_STORE)
            granted = rotated.json()
            if await status(granted["access_token"]) != 200:
                return HTMLResponse("Read failed", status_code=400, headers=NO_STORE)
            print("Browser callback, issuer, state, PKCE, refresh and synthetic status passed", flush=True)
            return RedirectResponse(issuer + "/connections", status_code=303, headers=NO_STORE)

        async def declined(_):
            return HTMLResponse('<p>Consent declined.</p><a href="/">Try again</a>', headers=NO_STORE)

        async def monitor():
            while not granted or auth.grants:
                await asyncio.sleep(0.2)
            if await status(granted["access_token"]) != 401:
                raise RuntimeError("Disconnect failed")
            print("Browser disconnect rejected the rotated access token", flush=True)

        browser = Starlette(routes=[Route("/", start), Route("/callback", callback), Route("/declined", declined)])
        web = Starlette(routes=issuer_routes(auth, lambda _: subject))
        await stack.enter_async_context(listener(web, issuer_socket))
        await stack.enter_async_context(listener(create_app(authority=auth), resource_socket))
        await stack.enter_async_context(listener(browser, client_socket))
        print(f"Open {client}/ then deny, retry, approve examples and disconnect.", flush=True)
        await monitor()


if __name__ == "__main__":
    asyncio.run(run())
