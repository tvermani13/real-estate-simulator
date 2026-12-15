# Hearthline MCP synthetic prototype

The prototype runs on loopback only. It is unauthenticated and has no access path to a saved profile,
a live listing provider or a saved search. Keep it off shared ingress. Do not send it credentials or
personal data. Starting the normal web app or Compose stack leaves MCP off.

## Run locally

Use Python 3.11 and Node 22 from the repository root. A fresh checkout uses `make bootstrap`.
For an existing development environment, install the additional pinned dependencies once.

```bash
(cd backend && ../.venv/bin/python -m pip install -r requirements-mcp.lock)
make test-mcp smoke-mcp
```

The smoke check starts an ephemeral loopback server, initializes an official Python SDK client,
discovers all three tools, calls each over Streamable HTTP and stops the server. It checks that
the process never imported application settings, database, notification or web modules.
`make verify` includes these checks alongside the normal suite. The backend image still installs
only `requirements.lock`.

For a local MCP client, start the adapter explicitly with
`PYTHONPATH=backend .venv/bin/python -m app.mcp.server`. Use `http://127.0.0.1:8765/mcp`
from a non-browser client without an Origin header. Stop it with Ctrl-C. No web process needs a restart.

## What the tools return

All three tools take `{}`. Each result includes `profile_source=synthetic` and `provider_mode=demo`.
No tool accepts an owner, workspace, profile, market, credential or provider override.

| Tool | Result |
| --- | --- |
| `hearthline_get_status` | Personalized access is false. Profile freshness is null. This describes the adapter only. |
| `hearthline_get_affordability` | Primary purchase range, monthly budget and financing assumptions from the existing calculator using the illustrative profile with $315 monthly dues. |
| `hearthline_preview_scan` | Up to five scored sample condos in Stamford, CT with at least two bedrooms. Prices and dues are generated examples. No transit, luxury, ownership or fee verification occurs. |

## Decision and baseline

On December 14, 2026 ET, GitHub main and the local checkout matched
[75c14e8](https://github.com/tvermani13/real-estate-simulator/commit/75c14e851d5035c2ec23e344d479da4031223534).
[Verify](https://github.com/tvermani13/real-estate-simulator/actions/runs/49434727045) passed on that
baseline. PRs 4–8 were merged and no PRs were open. Read-only DGX checks found the same checkout
revision and matching aggregate hashes of the running backend's Python source and the local app.
The frontend image contents were not compared.

The ARM64 backend reported migration 5, demo listing mode, platform sign-in off, a configured Market Hub
URL and no Smart Vault URL. Backend and frontend Compose labels included the Market Hub overlay.
These are configuration observations. Provider connectivity, account permissions, backups and restore
were outside this check. No tunnel client was found on the host PATH or among running container images.

Caddy forwards ordinary /api requests to FastAPI. Keep the prototype in a separate process with its
own listener, no database mount and no changes to that gateway. The adapter calls the same Python
engines as the web app. The shared preview service only fetches and ranks. The saved route retains
its lease, ownership check inside the write transaction, match updates, timestamps and legacy alerts.
The adapter explicitly constructs the demo provider regardless of the web app's configuration.

## Before connecting ChatGPT

1. Verify Platform tunnel permissions and ChatGPT workspace association independently. Rehearse
   discovery and all three synthetic calls in a fresh conversation. Test disconnect and ordinary
   web access. The local smoke check does not exercise the [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels).
   The hosted 120-second deadline includes queue time. Keep runtime credentials outside deployment sync.
2. Choose an external OAuth issuer and prove browser authorization, discovery, token exchange and
   refresh reachability. The tunnel can carry discovery but does not expose the issuer automatically.
   Require PKCE S256, exact callbacks, resource and client validation, expiry, consent, scopes,
   revocation and quotas. Resolve the principal inside Hearthline on each call. Preserve the
   single-worker verifier and test wrong-owner, wrong-workspace, guessed-ID and legacy isolation.
   A future adapter should call a narrow authenticated backend interface without mounting SQLite.
3. Record profile provenance first. Registration saves the illustrative defaults and the current
   lookup also supplies examples for a missing row. A row or a timestamp alone cannot establish
   that a person entered their finances. Return a missing-profile result until inputs are confirmed.
   Distinguish manual entries, imports and overrides. Preserve unknown dues before screening live listings.
4. Test the disclosure boundary again with synthetic sensitive markers, malformed protocol messages
   and failure paths before enabling any personal data. Returned fields reach ChatGPT. Keep raw balances,
   snapshots, tokens, recipient addresses and untrusted listing text out of responses and logs.
5. Rehearse a separate optional overlay, retaining Market Hub and the existing gateway. The current
   deployment script explicitly selects only the base Compose file. Verify rollback before any release.
