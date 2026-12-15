"""Exercise the official MCP client over a temporary loopback HTTP listener."""

import asyncio
import socket
import sys

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.mcp.server import HOST, create_app


async def check(url: str) -> None:
    expected = {"hearthline_get_status", "hearthline_get_affordability", "hearthline_preview_scan"}
    async with httpx.AsyncClient(trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as (reader, writer, _):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                catalog = await client.list_tools()
                if {tool.name for tool in catalog.tools} != expected:
                    raise RuntimeError("Unexpected MCP tool catalog")
                for name in sorted(expected):
                    response = await client.call_tool(name, {})
                    result = response.structuredContent or {}
                    if response.isError or result.get("profile_source") != "synthetic" or result.get("provider_mode") != "demo":
                        raise RuntimeError(f"Unexpected result for {name}")
                    print(f"{name} passed")


async def main() -> None:
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        config = uvicorn.Config(create_app(), log_level="error", access_log=False, proxy_headers=False)
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Local MCP startup failed")
                    await asyncio.sleep(0.01)
                await check(f"http://{HOST}:{sock.getsockname()[1]}/mcp")
        finally:
            server.should_exit = True
            await task

    if {"app.core.config", "app.core.database", "app.main", "app.services.notifications"} & sys.modules.keys():
        raise RuntimeError("Synthetic adapter loaded application settings, database, web app or notifications")


if __name__ == "__main__":
    asyncio.run(main())
