"""Browser-facing half of the synthetic OAuth rehearsal. Not mounted by app.main."""

from platform_context.fastapi import PlatformContextDenied
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request

from app.core.auth import current_principal
from app.core.platform import PlatformGuardMiddleware
from app.core.scope import Scope
from app.mcp.authorization import GrantAuthority, Denied
from app.mcp.oauth import issuer_routes


def browser_owner(request: Request) -> Scope:
    # Browser auth only. A platform context is always decisive, including on refusal.
    if "authorization" in request.headers:
        raise Denied
    try:
        return current_principal(request).scope
    except (HTTPException, PlatformContextDenied):
        raise Denied from None


def create_issuer(authority: GrantAuthority) -> PlatformGuardMiddleware:
    return PlatformGuardMiddleware(Starlette(routes=issuer_routes(authority, browser_owner)))
