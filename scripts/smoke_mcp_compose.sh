#!/usr/bin/env bash
# Isolated Compose project with the vendor's in-memory queue. No hosted credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
export HEARTHLINE_TUNNEL_ID=tunnel_22222222222222222222222222222222
export HEARTHLINE_TUNNEL_KEY_FILE=/dev/null
export COMPOSE_PROJECT_NAME="hearthline-mcp-check-$$"
base=(docker compose --env-file infra/.env.example -p "$COMPOSE_PROJECT_NAME" -f infra/docker-compose.yml)
overlay=("${base[@]}" -f infra/docker-compose.mcp.yml)
"${overlay[@]}" -f infra/docker-compose.markethub.yml config --quiet
if "${base[@]}" config --services | grep -q '^mcp'; then
  echo 'MCP must stay disabled in the default stack' >&2
  exit 1
fi
"${overlay[@]}" config --format json | python3 -c '
import json, sys
services = json.load(sys.stdin)["services"]
app = services["mcp"]
tunnel = services["mcp-tunnel"]
for spec in (app, tunnel):
    assert spec["read_only"] and spec["cap_drop"] == ["ALL"]
    assert not spec.get("ports") and not spec.get("volumes")
assert not app.get("environment") and not app.get("secrets")
assert set(app["networks"]) == {"mcp_egress"}
assert tunnel["network_mode"] == "service:mcp"
assert set(tunnel["environment"]) == {"CONTROL_PLANE_TUNNEL_ID"}
assert "--control-plane.api-key=file:/run/secrets/hearthline_tunnel_key" in tunnel["command"]
'
if [[ ${1:-} == --config-only ]]; then exit 0; fi
stack=("${overlay[@]}" -f infra/docker-compose.mcp-test.yml)
trap '"${stack[@]}" down --timeout 5' EXIT
"${stack[@]}" up --build --wait --wait-timeout 100 mcp mcp-tunnel
"${stack[@]}" exec -T mcp python -c '
from importlib.util import find_spec
assert not any(find_spec("app.core." + name) for name in ("config", "database", "auth"))
'
"${stack[@]}" exec -T mcp-tunnel python - <<'PY'
import json
import urllib.request
from pathlib import Path

url = json.loads(Path("/tmp/ready.json").read_text())["mcp_url"]
def rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
    })
    with urllib.request.urlopen(req, timeout=10) as response:
        return json.load(response)["result"]

rpc("initialize", {"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"1"}})
names = {tool["name"] for tool in rpc("tools/list", {})["tools"]}
assert names == {"hearthline_get_status", "hearthline_get_affordability", "hearthline_preview_scan"}
for name in names:
    result = rpc("tools/call", {"name": name, "arguments": {}})
    assert result["structuredContent"]["profile_source"] == "synthetic"
print("Isolated tunnel and adapter passed")
PY
docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' $("${stack[@]}" ps -q)
"${stack[@]}" stop mcp-tunnel
"${stack[@]}" exec -T mcp python -c 'import socket; socket.create_connection(("127.0.0.1",8765),2).close()'
