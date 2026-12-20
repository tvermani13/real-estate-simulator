"""Single-process opaque OAuth grants for the private MCP adapter.

Only hashes of codes and tokens are retained. A restart withdraws every grant.
All state transitions are synchronous and serialized by the adapter event loop.
"""

import base64
import hashlib
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from hmac import compare_digest
from typing import Protocol
from urllib.parse import urlsplit

from app.core.scope import Scope

MARKET = "hearthline.market:read"
BUDGET = "hearthline.affordability:read"
PROPERTIES = "hearthline.properties:read"
SCAN = "hearthline.properties:scan"
SIMULATE = "hearthline.simulations:run"
PERMISSIONS = {
    "hearthline_get_status": {MARKET},
    "hearthline_get_affordability": {BUDGET},
    "hearthline_list_searches": {PROPERTIES},
    "hearthline_get_matches": {PROPERTIES},
    "hearthline_preview_scan": {SCAN, BUDGET},
    "hearthline_analyze_property": {PROPERTIES, SIMULATE, BUDGET},
    "hearthline_compare_markets": {SCAN, BUDGET},
    "hearthline_compare_properties": {SIMULATE, BUDGET},
    "hearthline_analyze_house_hack": {SIMULATE},
    "hearthline_compare_acquisitions": {SCAN, SIMULATE, BUDGET},
    "hearthline_get_macro": {MARKET},
    "hearthline_compare_financing": {SIMULATE, BUDGET},
    "hearthline_simulate_risk": {SIMULATE, BUDGET},
}
SCOPES = frozenset().union(*PERMISSIONS.values())
CODE_TTL = 60
ACCESS_TTL = 300
GRANT_TTL = 8 * 3600
MAX_PENDING = 256


class Denied(Exception):
    """Never include credentials, caller input, or owner identifiers in an error."""


class InsufficientScope(Denied):
    pass


class QuotaExceeded(Denied):
    pass


@dataclass(frozen=True)
class Registration:
    issuer: str
    resource: str
    client_id: str
    redirect_uri: str

    def __post_init__(self):
        if not self.client_id or self.issuer.endswith("/"):
            raise ValueError("Invalid registration")
        for url in (self.issuer, self.resource, self.redirect_uri):
            parsed = urlsplit(url)
            loopback = parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
            if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                    or parsed.fragment or parsed.query or (parsed.scheme != "https" and not loopback)):
                raise ValueError("Expected an exact HTTPS URL or loopback test endpoint")


@dataclass(frozen=True)
class Request:
    registration: Registration
    owner: Scope
    scopes: frozenset[str]
    challenge: str
    state: str
    expires: float


@dataclass
class Grant:
    registration: Registration
    owner: Scope
    scopes: frozenset[str]
    expires: float
    access: bytes = b""
    access_expires: float = 0
    refresh: bytes = b""
    used: set[bytes] = field(default_factory=set)
    disconnect: bytes = b""
    disconnect_expires: float = 0


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def s256(verifier: str) -> str:
    return base64.urlsafe_b64encode(digest(verifier)).rstrip(b"=").decode()


def authorization_request(reg: Registration, params: dict[str, str]) -> tuple[frozenset[str], str, str]:
    """Validate the full request before sign-in and again before showing consent."""
    challenge = params.get("code_challenge", "")
    scopes = frozenset(params.get("scope", "").split())
    state = params.get("state", "")
    if (params.get("response_type") != "code" or params.get("client_id") != reg.client_id
            or params.get("resource") != reg.resource or params.get("redirect_uri") != reg.redirect_uri
            or params.get("code_challenge_method") != "S256"
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", challenge)
            or not 1 <= len(state) <= 512 or not scopes or not scopes <= SCOPES):
        raise Denied
    return scopes, challenge, state


class GrantAuthority(Protocol):
    registration: Registration

    def begin(self, owner: Scope, params: dict[str, str]) -> str: ...
    def consent(self, owner: Scope, nonce: str, approve: bool) -> tuple[str, str | None]: ...
    def exchange(self, params: dict[str, str]) -> dict: ...
    def authorize(self, token: str, operation: str | None = None, *, required=frozenset()) -> Scope: ...
    def review(self, owner: Scope) -> tuple[list[str], str] | None: ...
    def disconnect(self, owner: Scope, nonce: str) -> None: ...
    def revoke_owner(self, owner: Scope) -> None: ...
    def revoke_token(self, token: str) -> None: ...


class Authority:
    def __init__(self, registration: Registration, active_owner, *, clock=time.monotonic, limit=30):
        self.registration = registration
        self.active_owner = active_owner
        self.clock = clock
        self.limit = limit
        self.pending: dict[bytes, Request] = {}
        self.codes: dict[bytes, Request] = {}
        self.grants: dict[Scope, Grant] = {}
        self.usage: dict[Scope, deque[float]] = {}

    def _access_ttl(self, now: float) -> int:
        return ACCESS_TTL

    def _current(self, owner: Scope) -> bool:
        # Unavailable or ambiguous membership must never count as approval.
        try:
            if self.active_owner(owner) is True:
                return True
        except Exception:
            pass
        self.revoke_owner(owner)
        return False

    def _prune(self):
        now = self.clock()
        for table in (self.pending, self.codes, self.grants):
            for key in [k for k, value in table.items() if value.expires <= now]:
                del table[key]
        for owner in [k for k, times in self.usage.items() if not times or times[-1] <= now - 60]:
            del self.usage[owner]

    def begin(self, owner: Scope, params: dict[str, str]) -> str:
        self._prune()
        reg = self.registration
        scopes, challenge, state = authorization_request(reg, params)
        if not self._current(owner) or len(self.pending) + len(self.codes) >= MAX_PENDING:
            raise Denied
        nonce = secrets.token_urlsafe(32)
        self.pending[digest(nonce)] = Request(reg, owner, scopes, challenge, state, self.clock() + 300)
        return nonce

    def consent(self, owner: Scope, nonce: str, approve: bool) -> tuple[str, str | None]:
        self._prune()
        request = self.pending.pop(digest(nonce), None)
        if (not request or request.registration != self.registration or owner != request.owner
                or not self._current(owner)):
            raise Denied
        if not approve:
            return request.state, None
        code = secrets.token_urlsafe(32)
        self.codes[digest(code)] = Request(
            self.registration, owner, request.scopes, request.challenge, request.state, self.clock() + CODE_TTL,
        )
        return request.state, code

    def exchange(self, params: dict[str, str]) -> dict:
        self._prune()
        reg = self.registration
        if params.get("client_id") != reg.client_id or params.get("resource") != reg.resource:
            raise Denied
        kind = params.get("grant_type")
        if kind == "authorization_code":
            request = self.codes.pop(digest(params.get("code", "")), None)
            verifier = params.get("code_verifier", "")
            if (not request or request.registration != reg or params.get("redirect_uri") != reg.redirect_uri
                    or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier)
                    or not compare_digest(request.challenge, s256(verifier))
                    or not self._current(request.owner)):
                raise Denied
            # At most one active consent per owner for this registered client.
            self.revoke_owner(request.owner)
            grant = Grant(reg, request.owner, request.scopes, self.clock() + GRANT_TTL)
            self.grants[grant.owner] = grant
        elif kind == "refresh_token":
            key = digest(params.get("refresh_token", ""))
            for grant in list(self.grants.values()):
                if key in grant.used:
                    self.revoke_owner(grant.owner)
                    raise Denied
                if compare_digest(grant.refresh, key):
                    break
            else:
                raise Denied
            if (grant.registration != reg or not self._current(grant.owner)
                    or len(grant.used) >= 256):
                self.revoke_owner(grant.owner)
                raise Denied
            if "scope" in params and frozenset(params["scope"].split()) != grant.scopes:
                raise Denied
            grant.used.add(key)
        else:
            raise Denied

        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        grant.access = digest(access)
        grant.refresh = digest(refresh)
        now = self.clock()
        ttl = min(self._access_ttl(now), int(grant.expires - now))
        if ttl <= 0:
            self.revoke_owner(grant.owner)
            raise Denied
        grant.access_expires = now + ttl
        return {
            "access_token": access, "refresh_token": refresh, "token_type": "Bearer",
            "expires_in": ttl, "scope": " ".join(sorted(grant.scopes)),
        }

    def authorize(self, token: str, operation: str | None = None, *, required=frozenset()) -> Scope:
        self._prune()
        key = digest(token)
        for grant in self.grants.values():
            if compare_digest(key, grant.access):
                break
        else:
            raise Denied
        if not self._current(grant.owner) or grant.registration != self.registration:
            self.revoke_owner(grant.owner)
            raise Denied
        if self.clock() >= grant.access_expires:
            raise Denied
        if not required <= grant.scopes:
            raise InsufficientScope
        if operation is not None:
            if operation not in PERMISSIONS or not PERMISSIONS[operation] <= grant.scopes:
                raise InsufficientScope
            times = self.usage.setdefault(grant.owner, deque())
            now = self.clock()
            while times and times[0] <= now - 60:
                times.popleft()
            if len(times) >= self.limit:
                raise QuotaExceeded
            times.append(now)
        return grant.owner

    def review(self, owner: Scope) -> tuple[list[str], str] | None:
        """Issue one short-lived disconnect form for this exact grant."""
        self._prune()
        grant = self.grants.get(owner)
        if not grant:
            return None
        if grant.registration != self.registration or not self._current(owner):
            self.revoke_owner(owner)
            raise Denied
        nonce = secrets.token_urlsafe(32)
        grant.disconnect = digest(nonce)
        grant.disconnect_expires = min(grant.expires, self.clock() + 300)
        return sorted(grant.scopes), nonce

    def disconnect(self, owner: Scope, nonce: str) -> None:
        self._prune()
        grant = self.grants.get(owner)
        if (not grant or grant.registration != self.registration
                or self.clock() >= grant.disconnect_expires
                or not compare_digest(grant.disconnect, digest(nonce))):
            raise Denied
        self.revoke_owner(owner)

    def revoke_owner(self, owner: Scope) -> None:
        self.grants.pop(owner, None)
        for table in (self.pending, self.codes):
            for key in [k for k, value in table.items() if value.owner == owner]:
                del table[key]

    def revoke_token(self, token: str) -> None:
        key = digest(token)
        for grant in list(self.grants.values()):
            if compare_digest(grant.refresh, key) or compare_digest(grant.access, key):
                self.revoke_owner(grant.owner)
                return
