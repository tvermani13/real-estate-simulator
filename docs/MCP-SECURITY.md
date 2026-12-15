# MCP access boundary

The default web service has no MCP route. The isolated, opt-in adapter currently imports only synthetic
tools. Its image omits the database, configuration, sign-in, notification and live account modules.
Both OAuth test mode and the uncredentialed demo return examples. Neither can select a household.

## Consent rehearsal

The local test server registers one public client with an exact redirect and resource. An authenticated
browser principal must be supplied independently on both the consent page and form submission. The test
harness supplies an artificial identity. The form uses a one-time owner-bound nonce and checks Origin.
The adapter verifies S256, client, redirect, resource and expiration. Opaque access and refresh tokens
are looked up by digest. Codes last 60 seconds, access lasts at most five minutes and consent lasts at
most eight hours. Refresh rotates both credentials. A replay invalidates that family. Revoking either
credential cancels the owner's grant and pending flows. Starting another session cannot reset the
30-calls-per-minute owner quota.

The in-memory authority belongs to one event loop and loses grants when restarted. Do not deploy it
as a shared issuer. The production identity provider, current membership check, durable consent and
revocation UI, browser reachability and registered ChatGPT callback remain release gates. The browser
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
