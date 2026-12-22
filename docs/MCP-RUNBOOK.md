# Synthetic MCP transport checks

From a bootstrapped checkout run `make smoke-tunnel` and `make smoke-mcp-compose`.
The first verifies the [OpenAI client release](https://github.com/openai/tunnel-client/releases/latest)
against the archive digests pinned in the installer. It tests direct and proxied discovery, all tools,
disconnect, and a second pass with local OAuth consent and rotated credentials. The second builds the
ARM64 or AMD64 containers and tests the isolated loopback network with the official in-memory queue.
The test override removes runtime credentials. Both tests stop their temporary services.

The local queue cannot prove [hosted tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels)
permissions, browser reachability, or a ChatGPT invocation. Record those separately. Treat even derived
results as disclosures to ChatGPT. No household data is allowed in this demo.

## Private socket and proxy discovery

The final step of `make smoke-tunnel` uses two temporary accounts, a demo scan and a
confirmed example profile. The official development proxy forwards to a mode 0600
Unix socket in a mode 0700 directory. The nominal upstream TCP port never listens.
Only the issuer and the proxy use ephemeral loopback listeners. No remote credentials
or account database are required.

The test pins the expected proxy URL before discovery. The challenge must link to
metadata on that proxy, and the resource must match the full proxy path. Consent,
code exchange and refresh must all reject the nominal backend URL. With only market
permission, the status tool must refuse profile details. Its JSON challenge must
point at the same discovery URL as the proxy's HTTP challenge, describe the error
and request the market and affordability scopes. Reconnecting with expanded
permissions must invalidate the earlier token. A separate cookie-free client calls
six tools, compares the budget to the web result, checks
profile origins, tries the other account's search and verifies HTTP 401 after
disconnect. See [the test](../scripts/smoke_scoped_tunnel.py).

With tunnel-client v0.0.23 the local proxy passed this exercise. A separate doctor
probe attempted TCP instead of reaching the socket. The earlier hosted demo used TCP.
Require a separate hosted socket test before depending on this configuration.

## Signed-out HTTPS pilot

`make smoke-tunnel` also runs [the HTTPS pilot](../scripts/smoke_mcp_pilot.py).
It generates a disposable loopback certificate trusted only by the test clients.
It starts signed out, submits a one-time code, approves access, exchanges and
rotates credentials, runs both comparison scenarios and disconnects. It checks
the login file disappears and the old token receives HTTP 401. It uses an HTTP
client to submit browser forms. This does not verify ChatGPT sign-in.

[The staging launcher](../scripts/stage_mcp.py) is separate from the web app
and both Docker services. It serves only the protected thirteen-tool synthetic
catalog. It cannot select a household or a provider. For a future authorized
pilot use `PYTHONPATH=backend .venv/bin/python scripts/stage_mcp.py --help`.
It requires an approved HTTPS issuer origin, a matching certificate and key
outside the checkout, and the registered resource, public client ID and exact
ChatGPT callback. The launcher binds the TLS issuer and MCP resource only to
loopback on ports 9443 and 8765 respectively. It creates no hosted resources
and makes no changes to ingress. Keep proxy headers disabled and preserve
the registered Host and HTTPS scheme. Keep query strings, headers and request
bodies out of any upstream logs. Do not reuse the ordinary no-auth overlay.

The issuer prints a path in a private temporary directory. The operator enters
the single-use code from that file directly in the sign-in page. Keep it out of
chat, logs and shell history. It expires after five minutes or first use. A
browser form expires after two minutes. Granting consent requires a separate
decision. Use `/connections` in the same browser to disconnect. Stop both
listeners with Ctrl-C. The pilot ends within 30 minutes and keeps no durable
grants. Revoke any separately provisioned tunnel credentials after the test.

## Interactive OAuth check

Run `PYTHONPATH=backend .venv/bin/python scripts/smoke_mcp_browser.py` locally. Open the
printed loopback URL. The program starts an example client, issuer and protected resource
on three separate ports for up to five minutes. It supplies a synthetic identity without
a login and does not access saved records. Deny the first request, retry, allow the two
example read scopes, and disconnect. Check that the browser displays no active connection
and the program confirms rejection of the rotated access token.

On December 15, 2026 ET the browser check first failed on the consent POST, then exposed
a redirect blocked by form policy. The forms now preserve the origin while omitting the
path and query from the referrer. The authorization form permits the registered callback
origin in addition to self. The application still checks the complete registered URI.
Denial, retry, approval, issuer and state checks, S256 exchange, rotation, synthetic status
and disconnect all passed on the corrected flow.

The protected pass of `make smoke-tunnel` now additionally runs the official doctor with
automatic discovery and a placeholder key, checks HTTP 401 on the resource and HTTP 200
on the metadata, reconnects via the local proxy and verifies that revocation returns 401.
The static DGX demo uses disabled OAuth discovery. A protected hosted test must use its
own configuration and a reachable issuer. Never expose the loopback test issuer.

## Web continuity test

Run `make smoke-mcp-rollback` on a local Docker host. It creates a uniquely named project,
disables the backend env file, mounts a temporary memory filesystem for SQLite and assigns a
random loopback port to the gateway. One disposable session reads its own profile before,
during and after the offline overlay. The script checks the original three web container IDs,
the home page, readiness and identity. Requests for MCP paths on the gateway must return
404. The script removes only its own test project and image tags.

On December 15, 2026 ET this passed locally with the official development proxy. It did not
exercise production traffic, Tailscale, Market Hub, a real issuer or any live account.

## Optional DGX overlay

A production change requires separate authorization. Only use a dedicated synthetic tunnel, a restricted
runtime key readable by container UID 10001 kept outside the checkout, and a private workspace association.
The remote ignored infra environment file holds only the tunnel identifier and absolute key file path for
this overlay. The adapter and client share loopback on a dedicated bridge without a host port. The client
alone mounts the secret. Leave payload capture and admin UI disabled.

With Market Hub already present, the selected stack is constructed as follows. Omit the Market Hub file
on a host without that integration.

```bash
compose=(docker compose --env-file infra/.env -f infra/docker-compose.yml -f infra/docker-compose.markethub.yml -f infra/docker-compose.mcp.yml)
"${compose[@]}" config --quiet
"${compose[@]}" up -d --build --wait mcp mcp-tunnel
"${compose[@]}" ps mcp mcp-tunnel
```

Check ordinary web access and readiness before and after activation. Require successful doctor checks,
active polling, workspace discovery and a fresh ChatGPT synthetic status call before claiming success.
Subsequent releases include the hosted overlay only when both MCP containers are running
with the known Compose files. A stopped client, a partial stack or a test override cannot
reactivate polling during a routine web release. To disconnect and remove only this overlay,
keep the config available through removal and run the following commands.

```bash
"${compose[@]}" stop mcp-tunnel mcp
"${compose[@]}" rm -f mcp-tunnel mcp
curl -fsS http://127.0.0.1:8083/api/ready
```

Verify ordinary sign-in, the Market Hub network and Tailscale access still work. Remove the dedicated
plugin association and retire the test credential after the exercise. Do not remove the web stack or
any data volume to disable MCP.

## DGX rehearsal on December 14, 2026 ET

A temporary user service on the ARM64 DGX ran images built from `aa748f5` with the official
client 0.0.23 in local proxy mode. It continued independently after the launch connection closed.
Both containers shared a loopback-only namespace with external networking disabled, no host
mounts and no published ports. Discovery returned the three expected tools. All three returned
synthetic results and rejected caller-supplied owner IDs. The adapter stayed responsive when the
proxy stopped. A single sample showed 43.78 MiB for the adapter and 12.49 MiB for the client.
These numbers are not peak measurements.

The initial launch failed during systemd variable expansion. The retry used
`systemd-run --user --collect --expand-environment=no` with a 180-second service limit
and shorter container timeouts. Both temporary containers and both image tags were removed.
The same gateway, frontend and backend stayed healthy. The gateway readiness request returned
HTTP 200 before and after the exercise. This did not test hosted polling, interactive sign-in,
the ChatGPT workspace or a production overlay.

## Temporary private test

Use `scripts/temporary_mcp.sh` for a disposable run outside the deployed Compose project.
Use unique image tags of the form `hearthline-rehearsal-<short git SHA>-<8 random hex digits>`
with image variants `:adapter` and `:tunnel` from the two Dockerfile targets. Load the reviewed
images on the DGX first. The launcher removes both tags on exit. It never reads a deployment env
file. Pre-existing application containers are outside its lifecycle.

For a network-free test, set `tag` to that unique label. In a Linux user session with lingering
enabled and the script available, run the following from the repository root.

```bash
systemd-run --user --collect --expand-environment=no --unit="$tag" \
  --description=Hearthline-synthetic-test --property=RuntimeMaxSec=65 \
  /bin/bash -c "$(cat scripts/temporary_mcp.sh)" _ "$tag" offline 30
journalctl --user -u "$tag" --no-pager -o cat
```

The offline window accepts 20–120 seconds. A 30-second test on the DGX returned all three
examples after SSH disconnected. At expiry both container names and image tags disappeared.
The original web containers retained their IDs and readiness stayed at HTTP 200.

Hosted mode takes `hosted`, a duration of 180–86400 seconds and the dedicated tunnel identifier.
Set the service lifetime to the test window plus 35 seconds. Restrict the window to the remaining
credential lifetime. The connector waits up to 90 seconds for a dedicated, restricted key in
`/tmp/runtime-key` on its private tmpfs. Stream it via SSH standard input into
`docker exec -i "$tag-client"` with a restrictive umask and atomic rename. Never include a secret
in an argument, environment, journal entry or image. The adapter has its own filesystem. Only the
client runs doctor and outbound polling. See the dated hosted test below.

To terminate early, run `systemctl --user stop "$tag"`. Check the journal and confirm the two test
containers, test bridge and temporary tags are absent. Expiry stops local polling. It cannot
revoke a Platform credential or remove a ChatGPT plugin. Retire those separately.

## Hosted preflight on December 15, 2026 ET

The ARM64 client image opened a certificate-verified TLS 1.3 connection from an isolated
DGX bridge to the OpenAI API. A credential-free request to the tunnels endpoint returned
HTTP 401. The test bridge, client and test image were removed. This establishes DNS, routing
and TLS reachability only. It does not establish runtime authorization or successful polling.

The Platform UI accepted a dedicated temporary tunnel and retained the selected Personal
organization and one linked workspace. The signed-in ChatGPT plugin form offered Tunnel
and the matching identifier was entered. The restricted-key preview showed that selecting
Use under Tunnels selects Read as well. No credential was issued during this preflight.
The plugin form was left unsubmitted pending the restricted credential and client readiness.

The bounded offline launcher also passed discovery, all three calls, rejection of owner IDs
and automatic shutdown on the Mac using an ARM64 image built from `da75beb`. This demo
build omitted the extended scenarios, account, browser verifier and database modules.

## Hosted rehearsal on December 15, 2026 ET

The temporary ARM64 run used the same demo build, a dedicated workspace-linked tunnel
and a separate key restricted to Tunnels Read and Use. The first doctor check rejected
the warning log level without a structured format. Both launch paths now specify JSON.
The Compose smoke test runs the hosted flags through doctor with a dummy credential
before testing the proxy. Client v0.0.23 passed doctor and readiness on the DGX.

ChatGPT discovered exactly the status, affordability and preview tools. In a fresh
conversation the private plugin reported demo listings, synthetic inputs, disabled
personalization and unknown profile freshness. The displayed comfortable range of
$344,801–$459,734, monthly budget of $3,675 and one sample Stamford condo at $266,000
matched the local engines after rounding. This test used no OAuth, household records,
provider calls or public listener. It did not exercise the production Compose stack.

A spot check showed about 13 MiB for the client and 44 MiB for the adapter. After
stopping the temporary service, both test containers, the bridge and the temporary
image tags were absent. The existing frontend, backend and gateway kept their container
IDs and healthy status. The ordinary web readiness endpoint returned HTTP 200 before,
during and after the test. Local verification passed 137 backend and 23 MCP tests,
both tunnel proxy runs and the isolated Compose check.

The Platform key row showed Revoked after cleanup. The local runtime file was removed.
The temporary tunnel was deleted and the organization reported no tunnels. ChatGPT
confirmed disconnection and the private demo was deleted from Personal plugins.
The test conversation remains available to its owner. A future hosted rehearsal needs
a fresh tunnel, credential and private plugin.

## Hosted OAuth rehearsal on December 16 and 20, 2026 ET

**Result: incomplete.** The browser returned to ChatGPT after approval. The issuer
recorded no token exchange from ChatGPT and no active grant. The December 15
unauthenticated demo was the only successful hosted tool run at this point.
See the [subsequent successful exchange](#hosted-oauth-retry-on-december-20-2026-et).

### Setup and changes confined to the test

The test used the synthetic pilot from PR #9 (merge `b03d28f`),
a private ChatGPT plugin, a dedicated OpenAI tunnel and a separate key restricted
to Tunnels Read and Use. The DGX ran a disposable copy with loopback listeners
for the issuer (19443) and protected MCP resource (18765). A time-limited Tailscale
Funnel exposed only the synthetic HTTPS issuer on port 10000 in two separately
approved windows of at most 30 minutes. The MCP resource stayed private.
No production deployment, household data, account password or provider access
was involved.

- **December 16.** Configured the plugin manually after discovery trouble.
  Registered the plugin callback, public client ID, tunnel resource and S256
  challenge. Enabled the tunnel client's OAuth forwarding for the issuer and
  loopback HTTP for the local MCP target. The hosted request included
  `ui_locales`. The disposable copy accepted and ignored that field. It also
  logged route categories and token parameter presence and match flags without
  recording credential values. These edits were discarded with the test copy.
- **December 20.** Confirmed the old public route had expired. Starting the client
  before the local resource caused discovery to fail with connection refused.
  After starting the issuer and resource, restarting the client returned HTTP 200
  from readiness. The client fetched protected-resource metadata at
  `/.well-known/oauth-protected-resource/mcp` and issuer metadata successfully.
  The tunnel-specific metadata path returned 404. Unauthenticated MCP initialization
  returned 401 as expected. These checks establish client readiness only.

### Where the hosted flow stopped

The one-time synthetic login and consent page worked. After **Allow examples**,
the browser reached ChatGPT's OAuth callback and returned to **Continue connecting
app**. Retries produced the same result. Settings showed a disabled **Connect**
button. A new chat requesting one synthetic market example returned no tool result.
The issuer's Connections page reported no active demo connection.

The only recorded request to `/token` on December 20 was an intentional empty
POST from the Mac. It returned HTTP 400 and appeared in the issuer diagnostics.
This confirms the Mac could reach the endpoint. It leaves ChatGPT's ability to
reach it and the reason the exchange stopped unresolved.

### Teardown and retry

Verified the public route and test listeners were gone, stopped the tunnel client,
removed the DGX staging directory and local credential file, and preserved the test
chat. ChatGPT removed the temporary plugin. Platform confirmed tunnel deletion
and marked the key revoked. The ordinary web readiness check returned HTTP 200.

A retry requires fresh resources, a newly approved issuer window and a new
registration using the exact callback and resource. Start the issuer and resource
before the client. The adapter now ignores a single `ui_locales` display hint
and serves discovery at the exact registered `/v1/mcp/<tunnel-id>` metadata
suffix in addition to the existing discovery routes. Neither change proves
that ChatGPT can complete the callback.

The staging launcher reports fixed POST stage names and HTTP status only.
After approval, expect `Pilot consent HTTP 303` and then `Pilot token HTTP 200`.
Denial also returns 303. Check the consent decision and the active connection
separately. A token 400 indicates a rejected request. With no token event,
check the issuer listener and hosted forwarding before changing grant validation.
Keep separate probes outside the observation window. Compare the hosted callback outcome with tunnel forwarding
events and issuer request counts, without capturing codes, tokens or query strings.
Keep issuer, audience, redirect and PKCE validation intact. Require an active
grant and a successful authenticated synthetic tool call before claiming success.
Then complete the [remaining hosted checks](MCP-SECURITY.md#next-hosted-check).

## Hosted OAuth retry on December 20, 2026 ET

**The callback and authenticated synthetic reads passed on `69710b5`.** The
Mac passed 41 MCP tests and the three local tunnel exercises. The staged DGX
copy passed the signed-out HTTPS exercise through tunnel-client v0.0.23 on
ARM64. This run was separate from the earlier December 20 attempt.

1. Use a private workspace-linked tunnel and a dedicated key with only Tunnels
   Read and Use. Keep the reusable configuration separate from the short-lived
   issuer. Run the synthetic pilot before starting the tunnel client. Verify
   readiness and both discovery documents.
2. In ChatGPT's custom MCP form select the tunnel and OAuth. Use the exact
   callback displayed for the user-defined client. If the form was opened
   before the client was ready, select **Retry discovery**. Preserve the
   discovered token URL and authorization server base. This run used a public
   browser authorization endpoint and ChatGPT-generated tunnel routes for
   server-side requests. Do not paste those generated routes into another
   registration. Recheck the client ID after discovery, which cleared it here.
3. Use token authentication method `none`, S256 and the canonical tunnel
   resource. This run selected all five synthetic scopes, with market read as
   a base scope. Sign in with the one-time code and approve examples only.

Sign-in and consent returned 303, the issuer returned 200 on token POSTs and
Connections showed an active grant. The DGX logged a successful status call.
ChatGPT returned demo mode, synthetic source, personalization false and no
profile date. The market ranking was demo-2 then demo-1, with demo-5 missing
dues. The acquisition benchmark was demo-4 and the downside savings were
negative. The issuer logged both tool successes. The tunnel client still saw
a 404 on the tunnel-specific metadata probe at api.openai.com, while the
local resource-specific document and issuer metadata succeeded. The previous
failure was not isolated to one cause.

**Paired requests needed investigation.** Two paired requests prompted for
reconnection despite an active grant. In each case two token POSTs succeeded
close together and only one calculation completed before the prompt. The
market comparison succeeded after reconnect and again as a single request.
Token rotation invalidates the prior access token immediately. These observations
suggest overlapping refreshes but do not prove their order relative to each
tool request. After issuer-side disconnect, Connections showed no grant,
the next token POST returned 400 and ChatGPT required reconnection.

No household access or production deployment was tested. The owner requested
retention of the plugin, private tunnel registration and restricted 30-day
credential for retries. A saved registration is not a live issuer or grant.

### Paired-call retry

On December 20 the disconnected DGX test process was restarted within the
existing window. A process-only experiment set the access lifetime to 600
seconds. Some sign-in attempts failed before consent. A fresh one-time
sign-in and approval in the ChatGPT tab succeeded. The interrupted status
request needed a fresh submission. Both subsequent pairs completed without
a reconnect prompt, with four corresponding successful calculations in
the DGX log:

- Status and acquisition comparison returned synthetic mode and benchmark
  `demo-4`.
- Market and acquisition comparisons returned `demo-2` then `demo-1`,
  `demo-5` with missing dues and benchmark `demo-4`.

The issuer showed no active grant after disconnect. No provider or household
data was involved. The test did not time individual calls, isolate refresh
ordering or cross the ten-minute expiry boundary. Repeat paired calls near
refresh before claiming the race is resolved.

The checked-in version confines the longer limit to the disposable pilot and
also caps the reported lifetime at the remaining session time. No change to
the five-minute default for other authorities, replay handling or immediate
rotation invalidation. Test the final implementation locally with
`make test-mcp` and `make smoke-tunnel`. For the next hosted check, use
a fresh authorization request in a single tab. Complete the browser form
within two minutes. Do not reload a failed sign-in POST or reuse a login
file from an earlier process.

**Verification and shutdown.** Revision `ade3937` passed 143 backend tests and
42 MCP tests on the Mac, plus the local proxy, scoped socket and HTTPS pilot
exercises. The isolated ARM64 DGX copy passed all 42 MCP tests after staging
their shared `backend/tests/test_platform_context.py` fixture, and passed
the HTTPS loopback exercise. The hosted pairs used the temporary process
setting described above. The final deadline cap was tested locally and on
DGX loopback, without another hosted login.

At 14:46 UTC on December 20, 2026 the DGX reported no Funnel route on 10000,
no listeners on 19443, 18765 or 19872, and HTTP 200 on web readiness.
The restricted credential stays on the Mac outside Git. The private plugin
and tunnel registration remain for retries. The DGX temporary directory may
be cleared by the OS. Recreate the synthetic staging files if needed, verify
the callback and registration, then reconnect with a fresh browser session.
