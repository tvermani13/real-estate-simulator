"""Run explicitly with python -m app.mcp.server. No web app, database or account access."""

import logging
from contextlib import asynccontextmanager

import uvicorn
from mcp import types
from mcp.server import Server
from mcp.server.fastmcp.server import StreamableHTTPASGIApp
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.routing import Route

from app.mcp import contracts, oauth, tools
from app.mcp.authorization import Authority, Denied, InsufficientScope, QuotaExceeded, PERMISSIONS

audit = logging.getLogger("hearthline.synthetic")

HOST = "127.0.0.1"
PORT = 8765
CATALOG = {
    "hearthline_get_status": (
        "Describe this synthetic demo only. No live provider or saved profile is connected.",
        contracts.Status, tools.status,
    ),
    "hearthline_get_affordability": (
        "Show an illustrative primary purchase range for a fixed synthetic profile.",
        contracts.Affordability, tools.affordability,
    ),
    "hearthline_preview_scan": (
        "Score synthetic Stamford condos with at least two bedrooms. No live or verified inventory.",
        contracts.Preview, tools.preview,
    ),
}

server = Server(
    "Hearthline synthetic demo",
    instructions="All results are examples. Never present them as personal or live.",
)


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    request = server.request_context.request
    protected = request is not None and "hearthline.authority" in request.scope
    return [
        types.Tool(
            **({"_meta": {"securitySchemes": [
                {"type": "oauth2", "scopes": sorted(PERMISSIONS[name])}
            ]}} if protected else {}),
            name=name,
            description=description,
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            outputSchema=model.model_json_schema(mode="serialization"),
            annotations=types.ToolAnnotations(
                readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
            ),
        )
        for name, (description, model, _) in CATALOG.items()
    ]


def error(message: str) -> types.CallToolResult:
    return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])


# Reject all arguments ourselves so schema errors cannot echo caller-provided keys.
@server.call_tool(validate_input=False)
async def call_tool(name: str, arguments: dict) -> dict | types.CallToolResult:
    if arguments or name not in CATALOG:
        audit.info("Synthetic tool call rejected")
        return error("Only the listed synthetic tools with empty arguments are supported.")
    request = server.request_context.request
    if request is None:
        return error("Transport required.")
    authority = request.scope.get("hearthline.authority")
    if authority is not None:
        try:
            authority.authorize(oauth.bearer(request), name)
        except QuotaExceeded:
            return error("Request limit reached. Retry in a minute.")
        except InsufficientScope:
            return error("Additional consent required.")
        except Denied:
            return error("Authorization required.")
    _, model, handler = CATALOG[name]
    try:
        result = await handler()
        payload = model.model_validate(result).model_dump(mode="json")
    except Exception:
        # The SDK would otherwise include exception text in the tool result.
        audit.warning("Synthetic calculation failed for %s", name)
        return error("Synthetic calculation unavailable.")
    audit.info("Synthetic calculation succeeded for %s", name)
    return payload


def create_app(*, authority: Authority | None = None, browser_owner=None) -> Starlette:
    manager = StreamableHTTPSessionManager(
        app=server,
        stateless=True,
        json_response=True,
        max_request_body_size=16_384,
        security_settings=TransportSecuritySettings(allowed_hosts=[f"{HOST}:*"], allowed_origins=[]),
    )

    @asynccontextmanager
    async def lifespan(_: Starlette):
        async with manager.run():
            yield

    endpoint = StreamableHTTPASGIApp(manager)
    routes = []
    if authority is not None:
        if browser_owner is None:
            raise ValueError("OAuth requires a verified browser owner")
        routes.extend(oauth.routes(authority, browser_owner))
        endpoint = oauth.ProtectedMCP(endpoint, authority)
    routes.append(Route("/mcp", endpoint=endpoint))
    return Starlette(routes=routes, lifespan=lifespan)


def configure_logging() -> None:
    # SDK diagnostics can include untrusted tool names and request headers.
    logging.getLogger("mcp").setLevel(logging.CRITICAL)
    audit.setLevel(logging.INFO)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    configure_logging()
    uvicorn.run(create_app(), host=HOST, port=PORT, access_log=False, proxy_headers=False)
