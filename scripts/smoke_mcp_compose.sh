#!/usr/bin/env bash
# Isolated Compose project with the vendor's in-memory queue. No hosted credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
export HEARTHLINE_TUNNEL_ID=tunnel_22222222222222222222222222222222
export HEARTHLINE_TUNNEL_KEY_FILE=/dev/null
export COMPOSE_PROJECT_NAME="hearthline-mcp-check-$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
base=(docker compose --env-file infra/.env.example -p "$COMPOSE_PROJECT_NAME" -f infra/docker-compose.yml)
overlay=("${base[@]}" -f infra/docker-compose.mcp.yml)
"${overlay[@]}" -f infra/docker-compose.markethub.yml config --quiet
if "${base[@]}" config --services | grep -q '^mcp'; then
  echo 'MCP must stay disabled in the default stack' >&2
  exit 1
fi
"${overlay[@]}" config --no-env-resolution --format json | python3 -c '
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
assert "--log.format=json" in tunnel["command"]
'
if [[ ${1:-} == --config-only ]]; then exit 0; fi
stack=("${overlay[@]}" -f infra/docker-compose.mcp-test.yml)
cleanup() {
    "${stack[@]}" down --timeout 5
    for service in mcp-tunnel mcp; do
        tag="$COMPOSE_PROJECT_NAME-$service:latest"
        if docker image inspect "$tag" >/dev/null 2>&1; then
            docker image rm "$tag" >/dev/null
        fi
    done
}
trap cleanup EXIT
"${stack[@]}" up --build --wait --wait-timeout 100 mcp mcp-tunnel
"${stack[@]}" exec -T mcp python -c '
from importlib.util import find_spec
assert not any(find_spec("app.core." + name) for name in ("config", "database", "auth"))
assert not any(find_spec("app.services." + name) for name in
               ("mcp_pilot", "mcp_rehearsal", "mcp_grants", "mcp_reads", "mcp_consent", "profile_provenance"))
'
# The dev proxy replaces the hosted command. Run doctor with the original flags too.
# Use only a disposable placeholder and the already isolated synthetic listener.
# Never pipe the web stack's resolved configuration into the tunnel container.
"${overlay[@]}" config --no-env-resolution --format json mcp-tunnel | python3 -c '
import json, os, sys
service = json.load(sys.stdin)["services"]["mcp-tunnel"]
assert service["environment"] == {"CONTROL_PLANE_TUNNEL_ID": os.environ["HEARTHLINE_TUNNEL_ID"]}
json.dump({"environment": service["environment"], "command": service["command"]}, sys.stdout)
' | "${stack[@]}" exec -T mcp-tunnel python -c '
import json, os, subprocess, sys, tempfile
service = json.load(sys.stdin)
with tempfile.NamedTemporaryFile() as key:
    key.write(b"synthetic-check")
    key.flush()
    flags = service["command"][1:]
    flags = [("--control-plane.api-key=file:" + key.name if f.startswith("--control-plane.api-key=")
              else "--health.listen-addr=127.0.0.1:0" if f.startswith("--health.listen-addr=")
              else f) for f in flags]
    result = subprocess.run(["tunnel-client", "doctor", "--json", *flags],
                            env={**os.environ, **service["environment"]},
                            capture_output=True, timeout=15)
    report = json.loads(result.stdout)
    assert report["result"] == "ok" and result.returncode == 0, report.get("failed_checks")
    print("Hosted client flags passed doctor against the local adapter")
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
