"""Six protected read projections for disposable in-memory fixtures only.

No main entry point, host listener, environment opt-in, or application DB wiring.
Use a separate SDK server instance per test, never mutate the demo catalog.
"""

import sqlite3
from typing import Generic, Literal, TypeVar
from uuid import UUID

from mcp import types
from mcp.server import Server
from pydantic import ValidationError
from starlette.applications import Starlette

from app.mcp.authorization import Denied, GrantAuthority, InsufficientScope, QuotaExceeded
from app.mcp.oauth import bearer, challenge
from app.mcp.server import error, resource_app
from app.services.mcp_reads import (
    Budget, Closed, Listings, Missing, ResourceUnavailable, ScopedReads, Searches, Status, read_scopes,
)


class NoArguments(Closed):
    pass


class BySearch(Closed):
    search_id: UUID


class ByMatch(Closed):
    match_id: UUID


Payload = TypeVar("Payload")


class Example(Closed, Generic[Payload]):
    profile_source: Literal["synthetic"] = "synthetic"
    provider_mode: Literal["demo"] = "demo"
    personalized_access: Literal[False] = False
    result: Payload


TOOLS = {
    "hearthline_get_status": ("Review example profile readiness and freshness.", NoArguments, Example[Status]),
    "hearthline_get_affordability": ("Calculate an example primary budget.", NoArguments, Example[Budget | Missing]),
    "hearthline_list_searches": ("List this test owner's search IDs.", NoArguments, Example[Searches]),
    "hearthline_get_matches": ("List historical examples for a search.", BySearch, Example[Listings]),
    "hearthline_preview_scan": ("Preview Stamford demo condos without saving.", NoArguments, Example[Listings | Missing]),
    "hearthline_analyze_property": ("Recalculate one historical example.", ByMatch, Example[Listings | Missing]),
}


def create_rehearsal(authority: GrantAuthority, db: sqlite3.Connection) -> Starlette:
    if authority is None or any(row[2] for row in db.execute("PRAGMA database_list")):
        raise ValueError("Requires authorization and in-memory fixtures")
    reads = ScopedReads(authority, db)
    sdk = Server("Hearthline scoped rehearsal", instructions="Only synthetic fixtures. Never present as real.")

    @sdk.list_tools()
    async def catalog():
        return [
            types.Tool(
                name=name, description=description, inputSchema=args.model_json_schema(),
                outputSchema=model.model_json_schema(mode="serialization"),
                annotations=types.ToolAnnotations(
                    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False,
                ),
                _meta={"securitySchemes": [{"type": "oauth2", "scopes": sorted(read_scopes(name))}]},
            ) for name, (description, args, model) in TOOLS.items()
        ]

    @sdk.call_tool(validate_input=False)
    async def call(name: str, arguments: dict):
        if name not in TOOLS:
            return error("Unsupported tool.")
        _, args, output = TOOLS[name]
        try:
            inputs = args.model_validate(arguments)
        except ValidationError:
            return error("Invalid tool inputs.")
        identifier = None
        if isinstance(inputs, BySearch):
            identifier = str(inputs.search_id)
        elif isinstance(inputs, ByMatch):
            identifier = str(inputs.match_id)
        try:
            token = bearer(sdk.request_context.request)
            result = await reads.call(token, name, resource_id=identifier)
            return output(result=result).model_dump(mode="json")
        except QuotaExceeded:
            return error("Request limit reached. Retry in a minute.")
        except InsufficientScope:
            return error("Additional consent required.", challenge(authority, scopes=read_scopes(name)))
        except Denied:
            return error("Authorization required.", challenge(authority, invalid=True))
        except ResourceUnavailable:
            return error("Resource unavailable.")
        except Exception:
            return error("Example calculation unavailable.")

    return resource_app(sdk, authority)
