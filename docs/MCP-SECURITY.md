# MCP access boundary

The default web service has no MCP route. The isolated, opt-in adapter currently imports only synthetic
tools. Its image omits the database, configuration, sign-in, notification and live account modules.
Both OAuth test mode and the uncredentialed demo return examples. Neither can select a household.

## Consent rehearsal

The test issuer registers one public client with an exact redirect and resource. An authenticated
browser principal must be supplied independently on both the consent page and form submission. The fixed-example
smoke test supplies an artificial identity and runs the issuer and MCP resource on separate
loopback ports. The local proxy must preserve the 401 challenge and resource metadata URL.
Only the resource listener runs behind the test proxy. The form uses a one-time owner-bound nonce and checks Origin.
The adapter verifies S256, client, redirect, resource and expiration. Opaque access and refresh tokens
are looked up by digest. Codes last 60 seconds. The default access limit is five
minutes and consent lasts at most eight hours. Only the disposable synthetic
HTTPS pilot allows up to ten minutes per access token, capped by the remaining
pilot session (at most 30 minutes). The one-time login still expires in five
minutes. See the [paired-call test](MCP-RUNBOOK.md#paired-call-retry). Refresh rotates both credentials. A replay invalidates that family. Revoking either
credential cancels the owner's grant and pending flows. Starting another session cannot reset the
30-calls-per-minute owner quota.

The in-memory authority belongs to one event loop and loses grants when restarted. Do not deploy it
as a shared issuer. The production identity provider, current membership check, durable consent and
revocation across restarts, external browser reachability and a registered ChatGPT callback remain
release gates for production. The browser session is for consent only. The MCP endpoint accepts only an authorized bearer in protected mode.
A platform header at the MCP resource is rejected. Authorization cannot fall back to a session cookie.
See [OpenAI plugin authentication](https://developers.openai.com/plugins/build/auth) and
[OAuth security guidance](https://www.rfc-editor.org/rfc/rfc9700.html).

## Profile sources

The ordinary profile API now stores field origins in the existing scoped JSON row. Registration labels
defaults as examples. Legacy rows lack trusted origins. Partial saves preserve omitted fields. Edited
fields become manual or override entries. Only an explicit confirmation can promote unchanged examples.
Browser-supplied snapshot metadata and origin maps are ignored. Smart Vault imports, missing fields and
overrides are reconciled under a write lock after provider I/O. Origin timestamps record when Hearthline
learned a value, not the age of the upstream financial data.

The authenticated profile review endpoint reports field sources and unconfirmed inputs without amounts.
The internal analysis lookup returns no profile when any required primary input is missing or illustrative.
Confirmation does not consent to sharing. Any future external result must be projected onto allowlisted
fields, with no raw balances, recipient addresses, imported records or tokens. The adapter does not yet
have an authorized backend connection.

### Web sync credential ownership

The optional web sync credential now requires an exact `SMART_VAULT_TOKEN_OWNER`
in addition to the backend URL and credential. Bind it to `legacy:<user_id>` for one
legacy account or `platform:<workspace_id>:<owner_sub>` for one platform principal.
Only the authenticated scope can select it. A missing or unmatched binding disables
the server credential for that request, including in the status response. Existing
installations using a shared credential must bind it to its actual owner before
relying on one-click sync. Other users may supply their own one-time token in the
ordinary profile UI. The operator must verify the upstream account before binding.
Neither credential path is available through MCP.

## Offline owner isolation

`app.services.mcp_reads.ScopedReads` is a backend-only test boundary for the six initial reads.
It takes an injected query-only SQLite connection. The web application and standalone adapter exclude this service. The tests create temporary records for two platform owners, two
workspaces and a legacy user. The grant determines the owner for every operation. A scoped join
selects the parent search before disclosing a match. Property analysis additionally requires
property-read consent. The service rechecks the token before releasing results.

Searches are capped at 20 and matches at 10. The projections omit names, addresses, recipient
emails, free text, raw profile values and provider payloads. Historical rows carry last-seen
times and no active claim. Missing or illustrative primary inputs block personalized calculations.
Observed membership loss invalidates the grant. Registration changes invalidate pending consent
and code exchange. These checks do not authorize connecting a live household.

## Field freshness

The profile's saved input details distinguish the last recorded edit from the source measurement
date. A partial import preserves dates for untouched fields. Manual overrides clear upstream
dates on those fields. A missing, unzoned, malformed or future source time cannot establish
freshness. The snapshot summary, sync response, saved profile and field review
apply the same rule. A legacy source date after the recorded sync time is hidden
even if that date has since passed. Missing dates on older rows remain unknown. The offline status projection reports
the oldest verified source time across synced primary inputs only when all of them have one.
It reports no source time for an unconfirmed or manual-only profile. Snapshot timestamps say
nothing about whether the upstream connection is still active.

## Browser consent and disconnect

`app.services.mcp_consent.create_issuer` builds a separate test issuer. It calls Hearthline's
session and platform context verifier for each consent and disconnect request. Tests use
disposable users and an ephemeral signing key. Signed context verification takes priority over a
legacy cookie. A denied context ends the decision. Browser bearer headers are refused. Neither
`app.main` nor the standalone MCP listener mounts the issuer. The Docker adapter excludes the
browser verifier. Keep that separation when selecting a reachable issuer.

The authenticated `/connections` page displays only the current client's permissions and can
withdraw the current grant. A disconnect form expires in five minutes or at grant expiry, whichever
comes first. The form cannot revoke another owner's session or a replacement grant. Disconnect
removes access, refresh and pending approvals, and does not erase previous ChatGPT responses.
The resource checks the grant again before returning results. No profile is reachable in this flow.

## Restart and permission checks

The optional backend-only `StoredAuthority` uses an explicitly initialized SQLite table
in a disposable database. The web service has no migration or route for it. The
adapter image excludes the store and browser services. This is a bounded, single-client
test implementation for up to 64 concurrent grants. SQLite serializes each transition.
The state includes grant and nonce digests, consent, client state, scopes, refresh replay
history and rate-limit counters. AES-GCM binds it to the exact issuer, resource, client
and redirect, plus a restore generation held outside SQLite. Tests supply an
ephemeral 256-bit key and a simulated generation source.

A rejection can still consume a code or cancel a grant. A failed or ambiguous membership
check withdraws that owner's consent and pending requests. A missing table, corrupt
state, incorrect key or backward clock fails closed. Concurrent refresh reuse revokes
the family. A separately constructed issuer can withdraw a grant from the running
resource. These checks use temporary identities and an injected membership decision.
Deployment still needs an authenticated, current membership and entitlement source and
external key custody. The generation source must be authenticated, current and
independent of the backup. The store checks it before decryption and again before
committing. A missing or invalid generation, or a change during an operation, denies
access. [Restore tests](../backend/tests_mcp/test_grant_restart.py) restore a snapshot
taken before disconnect and advance the generation. The old code, access token and
refresh token fail even when the original encryption key is retained.

For a real restore, stop all readers and issuers, advance the generation outside the
restore set, retire the previous key, provision a new empty grant store and require
new consent. Never reuse a generation. A restore that rolls back the counter along
with the database and key can still revive grants. No production coordinator is
connected. Constant generation values are only used for disposable test databases.

The isolated demo returns static status with market access. The offline backend
requires both market and affordability scopes before reading any saved profile status.
It distinguishes missing, unconfirmed, manual, synced and mixed inputs. Overrides are
flagged separately. A future recording time invalidates that input and a source timestamp
later than its recording cannot establish freshness.

The issuer advertises issuer identification, and both approval and denial callbacks
return the exact issuer. The local client checks it before exchange. Tool-level
insufficient-scope errors carry a resource metadata challenge with just the required
permissions. The proxy rewrites the HTTP challenge but leaves the JSON tool
challenge unchanged. Both must lead to the same discovery metadata. The server
uses the registered resource path and fixed error descriptions in the tool
response. See [OpenAI authentication guidance](https://developers.openai.com/plugins/build/auth).
Use the actual private plugin's registered callback for a future hosted run.

## Scoped protocol rehearsal

The separate `mcp_rehearsal.create_rehearsal` factory accepts only an authorized,
query-only in-memory SQLite connection. It has no entry point. Tests create records in
a disposable database and exercise all six initial tools through the SDK's Streamable
HTTP transport in process and through the official local development proxy. The
[proxy test](MCP-RUNBOOK.md#private-socket-and-proxy-discovery) creates two disposable
legacy accounts. It keeps the browser cookie on the issuer and uses only the
proxy-facing resource as the token audience. The backend listens on a private Unix
socket and reads a query-only projection without sessions or grant material. The adapter image excludes the factory. The production web
service does not mount it. No household data belongs in the test database.

The outer result always labels the fixture as synthetic and personalized access as
disabled. The inner status describes the example record's provenance. Market-only
consent returns an OAuth challenge. Missing and unconfirmed profiles cannot use
defaults. The authorization check and advertised permission list use the same function.
Unknown and out-of-scope identifiers return the same error. The test compares both
MCP content formats and the complete fixture contents before and after requests.

## Next hosted check

The [December 20 retry](MCP-RUNBOOK.md#hosted-oauth-retry-on-december-20-2026-et)
verified hosted exchange and revocation with synthetic data. Check paired
requests across token refresh and confirm that a revoked or rotated credential
cannot be reused. Keep the automatically discovered token route for the
current tunnel and distinguish missing requests from issuer rejections.

Use an isolated staging identity origin with HTTPS and disposable accounts. Confirm the
browser can reach the sign-in page and that the client can discover the issuer, exchange
a code and refresh access tokens. The [tunnel guide](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
distinguishes MCP discovery from issuer reachability. Keep the application gateway unchanged.
Only the MCP resource goes behind the private tunnel. Registration must use the actual client
ID, canonical resource and exact callback shown by that private plugin.

Keep the staging issuer and protected resource in the same single-worker trust boundary
or use an authenticated authorization service. The adapter must not receive a household
database mount, a browser cookie, a platform signing key or the OAuth storage key. Use a
separate authenticated backend for scoped reads. The local in-memory rehearsal proves
the projection contract only. It is excluded from the hosted image.

Before enabling real profiles, repeat denial, approval, callback, refresh, replay, membership
loss, wrong-owner and disconnect checks across the hosted boundary. Validate key rotation
and restore invalidation. Verify both successful and rejected requests leave sanitized
logs. Replace the example-only consent with a description of exactly which derived fields
will reach ChatGPT. Keep background actions and all writes out of the read grants.
