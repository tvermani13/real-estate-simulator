"""One disposable browser identity for the protected synthetic catalog only.

Separate from the Hearthline sign-in, database, and default demo image. Terminating
the process destroys the browser session, one-time login and all OAuth grants.
"""

import secrets
import time
from hmac import compare_digest
from urllib.parse import urlencode, urlsplit

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse
from starlette.routing import Route

from app.core.scope import Scope
from app.mcp.authorization import Authority, Denied, Registration, authorization_request, digest
from app.mcp.oauth import FORM_HEADERS, NO_STORE, authorization_parameters, form, invalid, issuer_routes
from app.mcp.server import create_app

MAX_SECONDS = 1800
LOGIN = "__Host-hearthline-pilot-login"
SESSION = "__Host-hearthline-pilot-session"
OWNER = Scope.legacy("synthetic-only")
COOKIE = dict(secure=True, httponly=True, samesite="lax", path="/")


class SignInRequired(Exception):
    pass


class _PilotAuthority(Authority):
    """Only the disposable synthetic pilot uses a longer access lifetime."""

    def __init__(self, registration, active_owner, *, clock, deadline):
        super().__init__(registration, active_owner, clock=clock)
        self.deadline = deadline

    def _access_ttl(self, now: float) -> int:
        # Reduce early refreshes during paired calls without accepting rotated credentials.
        return min(600, int(self.deadline - now))


class Pilot:
    def __init__(self, registration: Registration, code_hash: bytes, *, clock=time.monotonic, seconds=MAX_SECONDS):
        issuer = urlsplit(registration.issuer)
        if (issuer.scheme != "https" or urlsplit(registration.redirect_uri).scheme != "https"
                or len(code_hash) != 32 or not 1 <= seconds <= MAX_SECONDS):
            raise ValueError("Expected HTTPS, a one-time code digest and a bounded pilot")
        self.host = issuer.netloc
        self.registration = registration
        self.clock = clock
        self.deadline = clock() + seconds
        self.login_until = min(self.deadline, clock() + 300)
        self.code = code_hash
        self.session = None
        self.pending = {}
        auth = _PilotAuthority(registration, self.active, clock=clock, deadline=self.deadline)
        self.resource = create_app(authority=auth)
        routes = issuer_routes(auth, self.owner, pilot=True)
        routes.append(Route("/signin", self.sign_in, methods=["POST"]))
        self._issuer = Starlette(routes=routes, exception_handlers={SignInRequired: self.prompt})

    def active(self, owner):
        return owner == OWNER and self.session is not None and self.clock() < self.deadline

    async def issuer(self, scope, receive, send):
        if scope["type"] == "http":
            request = Request(scope)
            if (scope["scheme"] != "https" or request.headers.getlist("host") != [self.host]
                    or "authorization" in request.headers or "x-platform-context" in request.headers
                    or self.clock() >= self.deadline):
                return await invalid()(scope, receive, send)
        await self._issuer(scope, receive, send)

    def owner(self, request: Request):
        if self.active(OWNER) and compare_digest(self.session, digest(request.cookies.get(SESSION, ""))):
            return OWNER
        if request.method == "GET" and self.code and self.clock() < self.login_until:
            raise SignInRequired
        raise Denied

    async def prompt(self, request: Request, _error):
        # Never accept a return URL from the browser. Store only a validated, relative path.
        if request.url.path == "/authorize":
            try:
                params = authorization_parameters(request)
                authorization_request(self.registration, params)
            except Denied:
                return invalid()
            target = "/authorize?" + urlencode(params)
        elif request.url.path == "/connections" and not request.url.query:
            target = "/connections"
        else:
            return invalid()
        now = self.clock()
        self.pending = {key: row for key, row in self.pending.items() if row[0] > now}
        if len(self.pending) >= 64:
            return invalid()
        nonce, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        self.pending[digest(nonce)] = (now + 120, digest(browser), target)
        response = HTMLResponse(
            '<h1>Sign in to the Hearthline test</h1>'
            '<p>This private test uses examples only. Never enter an account password or API key.</p>'
            '<form method="post" action="/signin">'
            f'<input type="hidden" name="nonce" value="{nonce}">'
            '<label>One-time test code <input name="code" type="password" autocomplete="one-time-code" '
            'required maxlength="43"></label><button>Continue</button></form>',
            headers=FORM_HEADERS,
        )
        response.set_cookie(LOGIN, browser, max_age=120, **COOKIE)
        return response

    async def sign_in(self, request: Request):
        try:
            if request.headers.getlist("origin") != [self.registration.issuer]:
                raise Denied
            fields = await form(request, {"nonce", "code"})
            pending = self.pending.pop(digest(fields.get("nonce", "")), None)
            now = self.clock()
            if (not pending or now >= min(pending[0], self.login_until) or not self.code
                    or not compare_digest(pending[1], digest(request.cookies.get(LOGIN, "")))
                    or not compare_digest(self.code, digest(fields.get("code", "")))):
                raise Denied
            self.pending.clear()
            self.code = None
            session = secrets.token_urlsafe(32)
            self.session = digest(session)
            response = RedirectResponse(pending[2], status_code=303, headers=NO_STORE)
            response.delete_cookie(LOGIN, **COOKIE)
            response.set_cookie(SESSION, session, max_age=int(self.deadline - now), **COOKIE)
            return response
        except Denied:
            return invalid()
