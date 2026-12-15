# MCP access boundary

The default web service has no MCP route. The isolated, opt-in adapter currently imports only synthetic
tools. Its image omits the database, configuration, sign-in, notification and live account modules.
Both OAuth test mode and the uncredentialed demo return examples. Neither can select a household.

## Consent rehearsal

The test issuer registers one public client with an exact redirect and resource. An authenticated
browser principal must be supplied independently on both the consent page and form submission. The socket
smoke test supplies an artificial identity and runs the issuer and MCP resource on separate
loopback ports. The local proxy must preserve the 401 challenge and resource metadata URL.
Only the resource listener runs behind the test proxy. The form uses a one-time owner-bound nonce and checks Origin.
The adapter verifies S256, client, redirect, resource and expiration. Opaque access and refresh tokens
are looked up by digest. Codes last 60 seconds, access lasts at most five minutes and consent lasts at
most eight hours. Refresh rotates both credentials. A replay invalidates that family. Revoking either
credential cancels the owner's grant and pending flows. Starting another session cannot reset the
30-calls-per-minute owner quota.

The in-memory authority belongs to one event loop and loses grants when restarted. Do not deploy it
as a shared issuer. The production identity provider, current membership check, durable consent and
revocation across restarts, external browser reachability and a registered ChatGPT callback remain
release gates. The browser
session is for consent only. The MCP endpoint accepts only an authorized bearer in protected mode.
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

## Offline owner isolation

`app.services.mcp_reads.ScopedReads` is a backend-only test boundary for the six initial reads.
It takes an injected query-only SQLite connection. No web or MCP route instantiates it and the
adapter image excludes it. The tests create temporary records for two platform owners, two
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
freshness. Missing dates on older rows remain unknown. The offline status projection reports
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
