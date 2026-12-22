"""OAuth endpoints for a pre-registered public client. Never installed on the web app."""

import html
import re
from urllib.parse import parse_qsl, urlencode, urlsplit

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from app.mcp.authorization import GrantAuthority, BUDGET, Denied, MARKET, PROPERTIES, SCAN, SCOPES, SIMULATE

DESCRIPTIONS = {
    MARKET: "Read provider status and sample interest rates",
    BUDGET: "Calculate buying ranges and monthly budgets for the example profile",
    PROPERTIES: "Read example saved searches and historical matches",
    SCAN: "Preview example listings without saving changes or notifying anyone",
    SIMULATE: "Compare example acquisition, financing and risk scenarios",
}

NO_STORE = {
    "Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
}

# A no-referrer document can submit Origin: null. Preserve the exact origin
# for CSRF validation without sending the authorization path or query.
FORM_HEADERS = {**NO_STORE, "Referrer-Policy": "strict-origin"}


def parameters(encoded: str, allowed: set[str]) -> dict[str, str]:
    try:
        pairs = parse_qsl(encoded, strict_parsing=True, keep_blank_values=True, max_num_fields=12)
    except ValueError:
        raise Denied from None
    fields = dict(pairs)
    if len(fields) != len(pairs) or not fields.keys() <= allowed:
        raise Denied
    return fields


async def form(request: Request, allowed: set[str]) -> dict[str, str]:
    types = request.headers.getlist("content-type")
    if (request.url.query or len(types) != 1
            or types[0].split(";")[0].strip().lower() != "application/x-www-form-urlencoded"):
        raise Denied
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > 8192:
            raise Denied
        body.extend(part)
    try:
        return parameters(body.decode("ascii"), allowed)
    except UnicodeError:
        raise Denied from None


def invalid(code="invalid_request") -> JSONResponse:
    return JSONResponse({"error": code}, status_code=400, headers=NO_STORE)


def bearer(request: Request) -> str:
    headers = request.headers.getlist("authorization")
    if (len(headers) != 1 or "x-platform-context" in request.headers
            or not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", headers[0], re.IGNORECASE)):
        raise Denied
    return headers[0][7:]


def challenge(authority: GrantAuthority, *, scopes=(), invalid=False) -> str:
    resource = urlsplit(authority.registration.resource)
    metadata = f"{resource.scheme}://{resource.netloc}/.well-known/oauth-protected-resource"
    # The proxy rewrites HTTP headers, but MCP tool challenges travel inside JSON.
    # Derive their discovery path only from the exact pre-registered audience.
    if resource.path != "/mcp":
        metadata += resource.path
    value = f'Bearer resource_metadata="{metadata}"'
    if scopes:
        value += f', error="insufficient_scope", scope="{" ".join(sorted(scopes))}"'
        value += ', error_description="Approve the required Hearthline permissions to continue."'
    elif invalid:
        value += ', error="invalid_token", error_description="Reconnect Hearthline to continue."'
    return value


class ProtectedMCP:
    def __init__(self, app, authority: GrantAuthority):
        self.app = app
        self.authority = authority

    async def __call__(self, scope, receive, send):
        request = Request(scope)
        try:
            self.authority.authorize(bearer(request))
        except Denied:
            response = Response(status_code=401, headers={
                **NO_STORE, "WWW-Authenticate": challenge(
                    self.authority, invalid="authorization" in request.headers,
                ),
            })
            return await response(scope, receive, send)
        scope["hearthline.authority"] = self.authority
        await self.app(scope, receive, send)


def resource_routes(authority: GrantAuthority) -> list[Route]:
    reg = authority.registration

    async def resource(_):
        return JSONResponse({
            "resource": reg.resource, "authorization_servers": [reg.issuer],
            "scopes_supported": sorted(SCOPES), "bearer_methods_supported": ["header"],
        })

    paths = ["", "/mcp"]
    # Startup discovery may use the public tunnel path before probing the local /mcp.
    # Only add the exact registered path, never a wildcard or a Starlette template.
    path = urlsplit(reg.resource).path
    if re.fullmatch(r"/v1/mcp/[A-Za-z0-9_-]+", path):
        paths.append(path)
    return [Route("/.well-known/oauth-protected-resource" + suffix, resource) for suffix in paths]


def authorization_parameters(request: Request) -> dict[str, str]:
    if len(request.url.query) > 4096:
        raise Denied
    params = parameters(request.url.query, {
        "response_type", "client_id", "redirect_uri", "scope", "resource",
        "state", "code_challenge", "code_challenge_method", "ui_locales",
    })
    # ChatGPT sends this optional display hint. Do not persist or reflect it.
    params.pop("ui_locales", None)
    return params


def issuer_routes(authority: GrantAuthority, browser_owner, *, pilot=False) -> list[Route]:
    """Expose on the issuer only. Resolve a verified browser identity on every decision."""
    reg = authority.registration
    if browser_owner is None or urlsplit(reg.issuer).path:
        raise ValueError("A verified browser owner and issuer origin are required")

    # Browsers may enforce form-action on redirects as well as the POST.
    # Only the configured callback origin may receive a cross-origin redirect.
    callback = urlsplit(reg.redirect_uri)
    if not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", callback.netloc):
        raise ValueError("Invalid callback origin")
    consent_headers = {
        **FORM_HEADERS,
        "Content-Security-Policy": (
            FORM_HEADERS["Content-Security-Policy"] + f" {callback.scheme}://{callback.netloc}"
        ),
    }

    def principal(request: Request):
        if (request.headers.getlist("host") != [urlsplit(reg.issuer).netloc]
                or request.url.scheme != urlsplit(reg.issuer).scheme
                or "authorization" in request.headers
                or request.method not in {"GET", "POST"}
                or (request.method == "POST" and request.headers.getlist("origin") != [reg.issuer])):
            raise Denied
        return browser_owner(request)

    async def connections(request: Request):
        try:
            owner = principal(request)
            if request.url.query:
                raise Denied
            if request.method == "POST":
                params = await form(request, {"nonce"})
                authority.disconnect(owner, params.get("nonce", ""))
                return RedirectResponse("/connections", status_code=303, headers=NO_STORE)
            review = authority.review(owner)
            if not review:
                return HTMLResponse("<h1>No active Hearthline demo connection</h1>", headers=NO_STORE)
            scopes, nonce = review
            permissions = "".join(f"<li>{html.escape(scope)}</li>" for scope in scopes)
            return HTMLResponse(
                f"<h1>Hearthline demo connection</h1><p>{html.escape(reg.client_id)}</p>"
                f"<ul>{permissions}</ul>"
                "<p>Disconnect to stop future requests. Previous ChatGPT responses will remain.</p>"
                '<form method="post" action="/connections">'
                f'<input type="hidden" name="nonce" value="{nonce}">'
                '<button type="submit">Disconnect</button></form>', headers=FORM_HEADERS,
            )
        except Denied:
            return invalid()

    async def metadata(_):
        return JSONResponse({
            "issuer": reg.issuer, "authorization_response_iss_parameter_supported": True,
            "authorization_endpoint": reg.issuer + "/authorize",
            "token_endpoint": reg.issuer + "/token",
            "revocation_endpoint": reg.issuer + "/revoke",
            "token_endpoint_auth_methods_supported": ["none"],
            "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "scopes_supported": sorted(SCOPES),
        })

    lifetime = "until the pilot stops (at most 30 minutes)" if pilot else "up to eight hours"

    async def consent(request: Request):
        try:
            owner = principal(request)
            if request.method == "GET":
                params = authorization_parameters(request)
                nonce = authority.begin(owner, params)
                scopes = "".join(
                    f"<li>{DESCRIPTIONS[name]} <code>{html.escape(name)}</code></li>"
                    for name in sorted(set(params["scope"].split()))
                )
                return HTMLResponse(
                    f"<h1>Connect {html.escape(reg.client_id)} to the Hearthline demo?</h1>"
                    f"<p>Requested permissions</p><ul>{scopes}</ul>"
                    f'<p>Access lasts {lifetime}. You can disconnect under <a href="/connections">Connections</a>.</p>'
                    "<p>ChatGPT can receive synthetic results only. No household data or writes.</p>"
                    '<form method="post" action="/authorize">'
                    f'<input type="hidden" name="nonce" value="{nonce}">'
                    '<button name="decision" value="deny">Deny</button>'
                    '<button name="decision" value="allow">Allow examples</button></form>',
                    headers=consent_headers,
                )
            params = await form(request, {"nonce", "decision"})
            if params.get("decision") not in {"allow", "deny"}:
                raise Denied
            state, code = authority.consent(owner, params.get("nonce", ""), params["decision"] == "allow")
            reply = {"code": code} if code else {"error": "access_denied"}
            query = urlencode({**reply, "state": state, "iss": reg.issuer})
            return RedirectResponse(reg.redirect_uri + "?" + query, status_code=303, headers=NO_STORE)
        except Denied:
            return invalid()

    async def token(request: Request):
        try:
            if "authorization" in request.headers or "x-platform-context" in request.headers:
                raise Denied
            params = await form(request, {
                "client_id", "grant_type", "resource", "redirect_uri", "code", "code_verifier",
                "refresh_token", "scope",
            })
            return JSONResponse(authority.exchange(params), headers=NO_STORE)
        except Denied:
            return invalid("invalid_grant")

    async def revoke(request: Request):
        try:
            if "authorization" in request.headers or "x-platform-context" in request.headers:
                raise Denied
            params = await form(request, {"client_id", "token", "token_type_hint"})
            if params.get("client_id") != reg.client_id or not params.get("token"):
                raise Denied
            authority.revoke_token(params["token"])
            return Response(status_code=200, headers=NO_STORE)
        except Denied:
            return invalid()

    return [
        Route("/.well-known/oauth-authorization-server", metadata),
        Route("/connections", connections, methods=["GET", "POST"]),
        Route("/authorize", consent, methods=["GET", "POST"]),
        Route("/token", token, methods=["POST"]),
        Route("/revoke", revoke, methods=["POST"]),
    ]
