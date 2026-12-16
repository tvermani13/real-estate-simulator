#!/usr/bin/env bash
# Run via a transient user service, outside any application project. No env files.
set -euo pipefail
tag=${1:-}
mode=${2:-}
ttl=${3:-}
tunnel=${4:-}
[[ $tag =~ ^hearthline-rehearsal-[0-9a-f]{7,40}-[0-9a-f]{8,16}$ ]] || exit 64
[[ $ttl =~ ^[1-9][0-9]{1,4}$ ]] && ((ttl >= 20 && ttl <= 86400)) || exit 64
case "$mode" in
  offline) [[ $# == 3 ]] && ((ttl <= 120)) || exit 64 ;;
  hosted) [[ $# == 4 && $tunnel =~ ^tunnel_[a-zA-Z0-9_-]{12,80}$ ]] && ((ttl >= 180)) || exit 64 ;;
  *) exit 64 ;;
esac
# Never take over another run or remove images that are already serving one.
for service in server client; do
  if docker container inspect "$tag-$service" >/dev/null 2>&1; then exit 73; fi
done
for image in adapter tunnel; do
  docker image inspect "$tag:$image" >/dev/null
done
adapter=
proxy=
bridge=
cleanup() {
  set +e
  if [[ -n $proxy ]]; then docker stop -t 3 "$proxy" >/dev/null 2>&1; fi
  if [[ -n $adapter ]]; then docker stop -t 3 "$adapter" >/dev/null 2>&1; fi
  if [[ -n $bridge ]]; then docker network rm "$bridge" >/dev/null; fi
  docker image rm "$tag:tunnel" "$tag:adapter" >/dev/null
}
trap cleanup EXIT
trap 'exit 1' TERM INT HUP
network=none
if [[ $mode == hosted ]]; then
  bridge=$(docker network create --driver bridge "$tag")
  network=$bridge
fi
flags=(--rm --init -d --cap-drop ALL --security-opt no-new-privileges --pids-limit 64
       --read-only --tmpfs /tmp:size=16m,mode=1777 --entrypoint timeout --log-driver none)
deadline=$((SECONDS + ttl))
adapter=$(docker run "${flags[@]}" --name "$tag-server" --network "$network" --cpus 0.5 --memory 512m \
  "$tag:adapter" -k 4s "${ttl}s" python -m app.mcp.server)
ready() {
  local end=$((SECONDS + $1))
  shift
  local id=$3
  until "$@" >/dev/null 2>&1; do
    if ! docker container inspect --format '{{.State.Running}}' "$id" 2>/dev/null | grep -qx true; then
      echo "Test container exited before readiness" >&2
      return 1
    fi
    if ((SECONDS >= end || SECONDS >= deadline)); then return 1; fi
    sleep 1
  done
}
ready 30 docker exec "$adapter" python -c 'import socket; socket.create_connection(("127.0.0.1",8765),2).close()'
docker exec "$adapter" python -c '
from importlib.util import find_spec
assert not any(find_spec("app." + name) for name in ("core.config","core.database","core.auth","services.mcp_reads"))
'
client=(docker run "${flags[@]}" --name "$tag-client" --network "container:$adapter" --cpus 0.25 --memory 256m)
if [[ $mode == offline ]]; then
  proxy=$("${client[@]}" "$tag:tunnel" -k 4s "$((deadline - SECONDS))s" tunnel-client dev proxy \
    --mcp-server-url=http://127.0.0.1:8765/mcp --health-listen-addr=127.0.0.1:8080 \
    --listen=127.0.0.1:0 --url-file=/tmp/ready.json --duration=120s)
  ready 15 docker exec "$proxy" test -s /tmp/ready.json
  docker exec -i "$proxy" python - <<'PY'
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
    print(name, "synthetic response verified")
    assert rpc("tools/call", {"name": name, "arguments": {"owner_id":"invalid"}})["isError"]
print("Rejected identity injection")
PY
else
  # The operator streams the restricted credential into this container's tmpfs
  # in a separate SSH session. The launcher never receives or logs it.
  proxy=$("${client[@]}" --env "CONTROL_PLANE_TUNNEL_ID=$tunnel" "$tag:tunnel" \
    -k 4s "$((deadline - SECONDS))s" sh -ec '
      for i in $(seq 1 90); do
        test -s /tmp/runtime-key && break
        sleep 1
      done
      test -s /tmp/runtime-key || exit 70
      set -- --control-plane.api-key=file:/tmp/runtime-key --mcp.server-url=http://127.0.0.1:8765/mcp \
        --mcp.oauth-discovery=disabled --health.listen-addr=127.0.0.1:8080 --log.format=json --log.level=warn
      timeout -k 2s 30s tunnel-client doctor "$@" >/dev/null 2>&1 || exit 71
      exec tunnel-client run "$@"
    ')
  echo "Waiting for restricted test credential and hosted readiness"
  ready 155 docker exec "$proxy" python -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8080/readyz",timeout=3).close()'
  echo "Hosted client ready"
fi
docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' "$adapter" "$proxy"
echo "Test ready. Automatic shutdown in $((deadline - SECONDS)) seconds."
while ((SECONDS < deadline)); do
  for id in "$proxy" "$adapter"; do
    if ! docker container inspect --format '{{.State.Running}}' "$id" 2>/dev/null | grep -qx true; then
      if ((SECONDS + 2 >= deadline)); then break 2; fi
      echo "Test container stopped early" >&2
      exit 1
    fi
  done
  sleep 2
done
echo "Test window closed"
