# Hearthline MCP synthetic prototype

The prototype runs on loopback only. The default three-tool demo is unauthenticated and has no access path to a saved profile,
a live listing provider or a saved search. Keep it off shared ingress. Do not send it credentials or
personal data. Starting the normal web app or Compose stack leaves MCP off.

See [connecting other AI tools](MCP-CLIENTS.md) for the verified Gemini CLI
and Grok CLI setup and remaining work for hosted clients.

## Acceptance record for December 15–20, 2026 ET

| Requested check | Evidence and boundary |
| --- | --- |
| ChatGPT discovery and status | A new private chat called all three static tools on the DGX. Status returned demo mode, synthetic inputs and no profile date. The [hosted rehearsal](MCP-RUNBOOK.md#hosted-rehearsal-on-december-15-2026-et) records results and teardown. |
| Disable MCP safely | DGX readiness stayed healthy after the temporary service stopped. The [local rollback](MCP-RUNBOOK.md#web-continuity-test) also kept the same authenticated session and web containers. Production overlay and Tailscale rollback remain untested. |
| Buying range and profile origins | Disposable accounts matched the web engine for identical inputs. [Scope tests](../backend/tests_mcp/test_disclosure.py) cover missing, unconfirmed, manually entered, imported and overridden fields. No real profile was used. |
| Stateless preview | [API tests](../backend/tests/test_api.py) compare saved records, scan timestamps and alert behavior. The in-memory MCP test also compares the full fixture before and after calls. |
| Authorization | [Scoped requests](../backend/tests_mcp/test_disclosure.py), [browser consent](../backend/tests_mcp/test_browser_consent.py), [token checks](../backend/tests_mcp/test_authorization.py) and [restart tests](../backend/tests_mcp/test_grant_restart.py) cover two platform owners, two workspaces, a legacy account, rotated and revoked access, wrong resources and guessed IDs. The [hosted OAuth retry](MCP-RUNBOOK.md#hosted-oauth-retry-on-december-20-2026-et) verified exchange, synthetic reads and disconnect. Paired calls passed in a follow-up synthetic trial. |
| Disclosure and limits | [Contract tests](../backend/tests_mcp/test_contracts.py) and scoped reads check response and log markers. [Market tests](../backend/tests/test_market_comparison.py) distinguish quota, timeout, unavailable, partial and empty results. Real provider access was excluded. |
| Stamford and Norwalk comparison | The local protected catalog tested the two-bedroom screen, price and dues limits and a separate missing-fee list. ChatGPT returned demo-2 and demo-1 in order, with demo-5 separated for missing dues. See the [paired-call retry](MCP-RUNBOOK.md#paired-call-retry). |
| Three acquisitions versus the cheapest qualifying condo | Local synthetic tools exercise walking times, cash differences, stress and missing evidence. The [transit tests](../backend/tests/test_transit.py) require entrance and walking evidence. The hosted synthetic comparison returned benchmark demo-4 and negative downside savings. Real inventory remains untested. |

The local suite covers three different catalogs. The unauthenticated demo has
three fixed tools. The protected scenario catalog has thirteen tools with invented data.
The six owner-scoped reads run in an independent in-memory rehearsal through the
[local proxy and a private socket](MCP-RUNBOOK.md#private-socket-and-proxy-discovery). None connects
ChatGPT to a saved household.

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

## Protected examples

The second pass of `make smoke-mcp` uses synthetic OAuth consent. It exercises 13 read-only
tools with a fixed example profile. Search history, listings, rates, rents, municipal evidence
and walking times are invented. No tools on this server can read the application database.

- List sample searches, inspect historical matches and analyze one sample property by ID.
- Compare up to four Connecticut markets. Pass `{"markets":["Stamford, CT","Norwalk, CT"]}`
  to `hearthline_compare_markets` for the two-bedroom screen. The defaults cap price at
  $450,000, dues at $400, and walking time at 15 minutes. Unknown fees have their own list.
- Compare property cash needs, financing, portfolio risk and illustrative macro rates.
- Underwrite a sample two-family and compare it with the lowest-priced qualifying condo.
  Five- and ten-year deltas cover housing and reinvestment only. They exclude household assets,
  income tax effects and changes to operating costs. The downside case reduces rent by 10%.
  Each of the three ranked condos shows the extra cash required relative to the benchmark.
  A separate review list reports missing legal and rent evidence without estimating returns.
- The acquisition result keeps a passive detached-house history separate from ranked condos.
  It requires explicit detached evidence and accepts up to twelve dated observations.
  Unknown dues prevent an affordability verdict. These examples do not persist observations
  or schedule scans.

The provider implementation budgets at most eight requests across four markets, reports
coverage per city and separates quota, timeout and incomplete results from empty inventory.
The optional local pedestrian router requires a foot-routing graph and verified station
entrances. Stop coordinates alone do not qualify a walk. Live listing licenses, actual train operations,
entrance and property evidence, municipal records and unit rents remain unverified.
A reported fee needs an independently recorded, matching monthly amount before the transit
screen can accept it. Blank evidence and conflicting amounts keep the property under review.

### Check scheduled train service

Download the Metro-North Railroad schedule from [MTA developer resources](https://www.mta.info/developers).
Pass the local archive and service date to the offline checker. The example uses Grand Central
as a sample destination. Choose another scheduled stop with `--destination-id`.

```bash
PYTHONPATH=backend .venv/bin/python -m app.services.rail_schedule /path/to/gtfsmnr.zip 2026-12-15
```

For December 15, 2026, the tested snapshot contained scheduled direct rail trips to Grand Central
from all four station stops. The command reports a digest, destination, date and counts. It
checks service exceptions, stop order and passenger pickup and drop-off permissions. No
schedule for a date is an error. A station without a qualifying trip receives no service
evidence. This snapshot had no station entrance rows, so a timetable alone cannot qualify a
walk. No feed is bundled with the plugin. Its example walk times remain synthetic.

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

## Hosted acceptance

A temporary DGX rehearsal on December 15, 2026 verified workspace association, the
[Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels),
three synthetic tools and a new ChatGPT conversation. The isolated service was stopped
and ordinary web readiness remained healthy. See the [runbook](MCP-RUNBOOK.md) for evidence.

The three static examples ran without user authentication. The separate
[HTTPS pilot](MCP-RUNBOOK.md#signed-out-https-pilot) passed both comparison
scenarios locally through the development proxy. Its one-time test identity
has no access to Hearthline accounts. The local protected tests
use the official client with an in-memory queue. The local Compose rollback retained one authenticated
web session throughout.

On the first December 16 and 20 attempts, the DGX synthetic issuer served sign-in and consent.
The browser returned to ChatGPT, but the issuer saw no hosted token request.
No authenticated tool call succeeded. See the [observations and teardown](MCP-RUNBOOK.md#hosted-oauth-rehearsal-on-december-16-and-20-2026-et).

A [later December 20 retry](MCP-RUNBOOK.md#hosted-oauth-retry-on-december-20-2026-et)
used automatic discovery and completed the hosted token exchange, status,
both comparisons and issuer-side disconnect. Paired requests initially required
reauthentication and passed in a [ten-minute token trial](MCP-RUNBOOK.md#paired-call-retry).
Full hosted acceptance and the production overlay remain open. Complete the
[authorization and profile checks](MCP-SECURITY.md) with a reachable issuer and synthetic
accounts before considering household access. The 120-second hosted deadline includes
queue time. Keep credentials outside deployment sync.
