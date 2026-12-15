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
Subsequent release scripts preserve the known overlays. To disconnect and remove only this overlay,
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
