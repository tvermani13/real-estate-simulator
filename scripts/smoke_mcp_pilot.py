"""TLS, signed-out consent and the two planned comparison requests through the real local queue."""

import asyncio
import ipaddress
import re
import ssl
import stat
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.mcp.authorization import PERMISSIONS, Registration
from app.mcp.server import HOST
from smoke_mcp import TUNNEL_ID, consent_and_rotate, local_proxy, require_challenge
from stage_mcp import loopback, serve


def test_tls(root):
    # An ephemeral, single-IP certificate. Trust it only inside this test's two clients.
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Hearthline test")])
    cert = (
        x509.CertificateBuilder().issuer_name(name).subject_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(minutes=5))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    certificate, private = root / "certificate.pem", root / "key.pem"
    certificate.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    private.chmod(0o600)
    return str(certificate), str(private), ssl.create_default_context(cafile=str(certificate))


def nonce(response):
    found = re.search(r'name="nonce" value="([^"]+)"', response.text)
    if not found or response.status_code != 200:
        raise RuntimeError("No valid browser form")
    return found[1]


async def scenarios(endpoint, access):
    async with (
        httpx.AsyncClient(trust_env=False, headers={"Authorization": "Bearer " + access}) as http,
        streamable_http_client(endpoint, http_client=http) as (reader, writer, _),
        ClientSession(reader, writer) as client,
    ):
        await client.initialize()
        if {tool.name for tool in (await client.list_tools()).tools} != set(PERMISSIONS):
            raise RuntimeError("Unexpected protected catalog")

        async def call(tool, **args):
            reply = await client.call_tool("hearthline_" + tool, args)
            result = reply.structuredContent or {}
            if (reply.isError or result.get("profile_source") != "synthetic"
                    or result.get("provider_mode") != "demo" or access in reply.model_dump_json()):
                raise RuntimeError("Unexpected tool disclosure")
            return result

        status = await call("get_status")
        if status["personalized_access"] is not False or status["profile_as_of"] is not None:
            raise RuntimeError("Pilot did not identify itself as synthetic")
        markets = ["Stamford, CT", "Norwalk, CT"]
        result = await call("compare_markets", markets=markets, min_bedrooms=2,
                            max_price=450000, max_hoa_monthly=400)
        if (result["partial"] or [m["market"] for m in result["coverage"]] != markets
                or [r["listing_id"] for r in result["ranked"]] != ["demo-2", "demo-1"]
                or [r["listing_id"] for r in result["missing_dues"]] != ["demo-5"]
                or result["missing_dues"][0]["monthly_cost"] is not None):
            raise RuntimeError("City coverage, ranking or missing-dues separation failed")
        deals = await call("compare_acquisitions")
        base = deals["benchmark"]
        rows = deals["best_three"]
        if (deals["partial"] or deals["route_source"] != "simulated"
                or base["listing_id"] != "demo-4" or len(rows) != 3
                or not all(row["walk_minutes"] and row["extra_cash_vs_benchmark"] ==
                           round(row["cash_required"] - base["cash_required"], 2) for row in rows)
                or deals["comparison"]["downside_monthly_savings"] >= deals["comparison"]["monthly_savings"]
                or not deals["two_family_review"][0]["missing"]):
            raise RuntimeError("Acquisition comparison failed")


async def exercise(binary):
    async with asyncio.timeout(45):
        with tempfile.TemporaryDirectory() as directory, loopback(0) as issuer, loopback(0) as resource:
            cert, key, trust = test_tls(Path(directory))
            origin = f"https://{HOST}:{issuer.getsockname()[1]}"
            upstream = f"http://{HOST}:{resource.getsockname()[1]}/mcp"
            with loopback(0) as reserved:
                listen = f"{HOST}:{reserved.getsockname()[1]}"
            reg = Registration(origin, f"http://{listen}/v1/mcp/{TUNNEL_ID}",
                               "hearthline-local", "https://client.invalid/callback")
            async with serve(reg, issuer, resource, cert, key) as (path, _, _, _):
                if stat.S_IMODE(path.stat().st_mode) != 0o600 or stat.S_IMODE(path.parent.stat().st_mode) != 0o700:
                    raise RuntimeError("Unsafe login code permissions")
                browser_cookies = httpx.Cookies()

                async def sign_in(browser, page):
                    if 'action="/signin"' not in page.text or 'value="allow"' in page.text:
                        raise RuntimeError("Sign-in step missing")
                    login = await browser.post("/signin", headers={"Origin": origin}, data={
                        "nonce": nonce(page), "code": path.read_text(),
                    })
                    if login.status_code != 303 or not login.headers["location"].startswith("/authorize?"):
                        raise RuntimeError("Could not resume consent")
                    browser_cookies.update(browser.cookies)
                    return await browser.get(login.headers["location"])

                async with local_proxy(binary, upstream, listen) as endpoint:
                    if endpoint != reg.resource:
                        raise RuntimeError("Unexpected proxy resource")
                    access = await consent_and_rotate(reg, upstream=upstream, verify=trust, sign_in=sign_in)
                    await scenarios(endpoint, access)
                    async with httpx.AsyncClient(base_url=origin, verify=trust, trust_env=False,
                                                 cookies=browser_cookies) as browser:
                        form = await browser.get("/connections")
                        reply = await browser.post("/connections", headers={"Origin": origin},
                                                   data={"nonce": nonce(form)})
                        if reply.status_code != 303:
                            raise RuntimeError("Disconnect failed")
                    async with httpx.AsyncClient(trust_env=False) as client:
                        await require_challenge(client, endpoint, access)
                    async with asyncio.timeout(2):
                        while path.exists():
                            await asyncio.sleep(0.05)
            if path.parent.exists():
                raise RuntimeError("Temporary login directory remained")
    if {"app.core.config", "app.core.database", "app.main", "app.services.notifications"} & sys.modules.keys():
        raise RuntimeError("Pilot imported an account or notification path")
    print("HTTPS pilot passed sign-in, consent, both synthetic comparisons, disconnect and cleanup")


if __name__ == "__main__":
    asyncio.run(exercise(sys.argv[1]))
