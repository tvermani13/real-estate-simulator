# Connecting Hearthline to other AI tools

Use the three-tool loopback demo to check a local MCP client. For Gemini Apps
or Grok Bot, plan a separate authenticated integration. There is currently
no shared hosted URL to paste into either service.

| Client | What is verified | Boundary |
| --- | --- | --- |
| ChatGPT | The [private DGX pilot](MCP-RUNBOOK.md#hosted-oauth-retry-on-december-20-2026-et) exchanged tokens, returned synthetic results and blocked access after disconnect. | The registration remains. The issuer, tunnel client and grant stopped. |
| Gemini CLI 0.25.0 | The installed Mac CLI reported Connected on loopback using project settings. | Registration and connectivity only. |
| Grok CLI 1.0.13 | The installed Mac CLI completed the MCP handshake and discovered three tools using user settings in an isolated home. | This tested the local CLI. Grok Bot runs separately. |
| Gemini Apps and Grok Bot | Both vendors document custom MCP connections. | Neither hosted client has been connected to Hearthline. |

The CLI checks used temporary settings, without a model prompt or a persistent
change to the user's configuration. They did not exercise the protected
thirteen-tool catalog. No client has been approved for live household data.

## Local demo on a Mac

Use a private machine. Any local process that can reach the listener can call
the demo. Keep it on loopback. Do not forward it through Funnel or a public
proxy. Use only invented examples, since a connected AI may receive tool output.

1. From the repository root, use the [Python setup](MCP.md#run-locally).
   With the optional MCP dependencies installed, leave this command running
   in the first terminal.

   ```bash
   PYTHONPATH=backend .venv/bin/python -m app.mcp.server
   ```

2. In another terminal, choose a client below. Use an unused server name to
   avoid replacing an existing entry. Start the AI client from a clean folder
   with no private files. The server uses Streamable HTTP at
   `http://127.0.0.1:8765/mcp`. This demo takes no bearer token or API key.

### Gemini CLI

Run these commands from the folder where you want the project settings.
Keep its generated settings file out of source control.

```bash
gemini mcp add --scope project --transport http hearthline-demo http://127.0.0.1:8765/mcp
gemini mcp list
```

Start `gemini` in the same folder. Check `/mcp` for Hearthline. See
[Gemini CLI MCP configuration](https://geminicli.com/docs/tools/mcp-server/).

### Grok CLI

This example adds a user-level entry available across projects. Remove it
when finished. Project scope was blocked in an untrusted test folder.
Use project scope only in an already trusted folder you control.

```bash
grok mcp add --scope user --transport http hearthline-demo http://127.0.0.1:8765/mcp
grok mcp doctor hearthline-demo
```

Expect a successful handshake and three tools. Start `grok` for an optional
model check. See the [Grok CLI MCP guide](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/07-mcp-servers.md).

### Check and remove

In either client, ask for a fresh call to `hearthline_get_status` with empty
arguments. Expect `provider_mode=demo`, `profile_source=synthetic`,
`personalized_access=false` and `profile_as_of=null`. The other tools are
`hearthline_get_affordability` and `hearthline_preview_scan`. If a client
requires a browser Origin or only supports stdio, this HTTP listener may
reject it. Preserve host and origin validation.

Run only the removal command for the entry you added. For project scope,
use the same folder. Stop the first terminal with Ctrl+C.

```bash
gemini mcp remove --scope project hearthline-demo
grok mcp remove --scope user hearthline-demo
```

## Hosted Gemini Apps and Grok Bot

The OpenAI tunnel ID, tunnel key, generated token route and ChatGPT callback
belong to that integration. Do not copy them to another vendor. The former
public pilot URL served only OAuth. It cannot answer MCP requests.

Before trying either UI, provide a separately authenticated HTTPS MCP
resource reachable by that provider, with an issuer reachable by the browser
and the provider's token client. The current [launcher](../scripts/stage_mcp.py)
requires a ChatGPT callback and one pre-registered public client. Its transport
also expects loopback. A hosted adaptation needs explicit forwarding and host
policy, exact provider callback registration, and matching discovery, client
authentication, audience, scopes and PKCE. Preserve separate grants and
revocation for each client. Start with synthetic status only.

- **Gemini Apps.** In the web app, open Settings, then Connected Apps
  (sometimes under Personal Intelligence). Under Custom apps, add the new MCP
  URL. Review Advanced features if manual credentials are requested. Google
  lists account, region, age, language and history requirements. Its developer
  guidance also flags missing registration endpoints. Validate the supported
  registration flow before assuming the existing static client can work.
  See [Gemini Apps setup](https://support.google.com/gemini/answer/17209137)
  and [Google OAuth requirements](https://developers.google.com/connected-apps/mcp/oauth).
- **Grok Bot.** In the desktop app, open Connect apps, choose Add a custom
  connector, select Remote HTTPS and enter the new server URL. Configure
  the provider-specific OAuth client, then choose Add plugin. Verify any
  team policy first. A command connector runs on the Bot's cloud computer
  and cannot reach your Mac via localhost. See [Grok Bot setup](https://docs.grok.com/grok-bot/computer-and-apps)
  and [supported MCP authentication](https://docs.grok.com/grok-bot/mcp).

For each hosted client, verify discovery, consent, one authenticated status
call, a denied scope, two calls across a refresh boundary, and rejection
after disconnect. Record server-side evidence without tokens or callback
queries. Follow the [security checks](MCP-SECURITY.md#next-hosted-check)
before considering additional tools or any real data.
