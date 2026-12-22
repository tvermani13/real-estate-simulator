"""Temporary synthetic OAuth pilot. Bind both listeners only on IPv4 loopback."""

import argparse
import asyncio
import os
import secrets
import socket
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from app.mcp.authorization import Registration, digest
from app.mcp.server import HOST, configure_logging
from app.services.mcp_pilot import MAX_SECONDS, Pilot
from smoke_mcp import listener


def loopback(port):
    sock = socket.socket()
    try:
        sock.bind((HOST, port))
        return sock
    except BaseException:
        sock.close()
        raise


def trace_exchange(issuer):
    """Report only fixed stage labels and response status, including pre-handler rejections."""
    stages = {
        ("POST", "/signin"): "sign-in",
        ("POST", "/authorize"): "consent",
        ("POST", "/token"): "token",
    }

    async def traced(scope, receive, send):
        stage = stages.get((scope.get("method"), scope.get("path")))
        if not stage:
            return await issuer(scope, receive, send)

        async def report(message):
            if message["type"] == "http.response.start":
                print(f"Pilot {stage} HTTP {message['status']}", flush=True)
            await send(message)

        await issuer(scope, receive, report)

    return traced


@asynccontextmanager
async def serve(reg, issuer, resource, certificate, private_key, *, seconds=MAX_SECONDS):
    if any(sock.getsockname()[0] != HOST for sock in (issuer, resource)) or not certificate or not private_key:
        raise ValueError("Pilot requires loopback sockets and a TLS key pair")
    configure_logging()
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "login"
        with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w") as handle:
            code = secrets.token_urlsafe(32)
            pilot = Pilot(reg, digest(code), seconds=seconds)
            handle.write(code)
            del code

        async def retire_code():
            while pilot.code is not None and pilot.clock() < pilot.login_until:
                await asyncio.sleep(0.1)
            path.unlink(missing_ok=True)

        async with (
            listener(trace_exchange(pilot.issuer), issuer, certificate=certificate, private_key=private_key) as web,
            listener(pilot.resource, resource) as mcp,
        ):
            cleanup = asyncio.create_task(retire_code())
            try:
                yield path, pilot, web, mcp
            finally:
                cleanup.cancel()
                await asyncio.gather(cleanup, return_exceptions=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("issuer", "resource", "client-id", "redirect-uri", "certificate", "private-key"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--issuer-port", type=int, default=9443)
    parser.add_argument("--mcp-port", type=int, default=8765)
    parser.add_argument("--seconds", type=int, default=MAX_SECONDS)
    args = parser.parse_args()
    reg = Registration(args.issuer, args.resource, args.client_id, args.redirect_uri)
    if urlsplit(reg.resource).scheme != "https" or urlsplit(reg.redirect_uri).hostname != "chatgpt.com":
        parser.error("Use the exact HTTPS resource and registered ChatGPT redirect")
    with loopback(args.issuer_port) as issuer, loopback(args.mcp_port) as resource:
        async with serve(reg, issuer, resource, args.certificate, args.private_key, seconds=args.seconds) as running:
            path, pilot, web, mcp = running
            print(f"One-time sign-in file (valid up to five minutes): {path}", flush=True)
            while pilot.clock() < pilot.deadline and not web.should_exit and not mcp.should_exit:
                await asyncio.sleep(0.2)


if __name__ == "__main__":
    asyncio.run(main())
