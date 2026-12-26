#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DGX_SSH="${DGX_SSH:-tvermani13@100.72.234.104}"
DGX_DIR="${DGX_DIR:-/home/tvermani13/projects/real-estate-simulator}"
DGX_SSH_CONFIG="${DGX_SSH_CONFIG:-}"

SSH_ARGS=(-o BatchMode=yes)
RSYNC_SSH=(ssh -o BatchMode=yes)
if [[ -n "$DGX_SSH_CONFIG" ]]; then
  SSH_ARGS=(-F "$DGX_SSH_CONFIG" "${SSH_ARGS[@]}")
  RSYNC_SSH=(ssh -F "$DGX_SSH_CONFIG" -o BatchMode=yes)
fi

# Preserve the running overlay selection. Only accept known Compose filenames.
# A first activation is a separate operator action, never a side effect of a release.
active_files=$(ssh "${SSH_ARGS[@]}" "$DGX_SSH" \
  "cd '$DGX_DIR' 2>/dev/null || exit 0; docker ps -a --filter label=com.docker.compose.project=hearthline --format '{{.State}} {{.Label \"com.docker.compose.service\"}} {{.Label \"com.docker.compose.project.config_files\"}}'")
compose="docker compose --env-file infra/.env -f infra/docker-compose.yml"
targets="backend frontend"
if [[ "$active_files" == *docker-compose.platform.yml* ]]; then
  compose+=" -f infra/docker-compose.platform.yml"
elif [[ "$active_files" == *docker-compose.markethub.yml* ]]; then
  compose+=" -f infra/docker-compose.markethub.yml"
fi
# Stopped services may be an intentional disconnect. Neither a stale label nor
# an offline test override is permission to start hosted polling.
active_mcp() {
  local service=$1
  awk -v name="$service" '
    $1 == "running" && $2 == name {
      sub(/^[^ ]+ [^ ]+ /, "")
      n = split($0, files, ",")
      for (i = 1; i <= n; i++) {
        sub(/^.*\//, "", files[i])
        if (files[i] == "docker-compose.mcp.yml") enabled = 1
        else if (files[i] != "docker-compose.yml" && files[i] != "docker-compose.markethub.yml" && files[i] != "docker-compose.platform.yml") unknown = 1
      }
    }
    END { exit !(enabled && !unknown) }
  ' <<<"$active_files"
}
if active_mcp mcp && active_mcp mcp-tunnel; then
  compose+=" -f infra/docker-compose.mcp.yml"
  targets+=" mcp mcp-tunnel"
fi

printf 'Syncing Hearthline to %s:%s\n' "$DGX_SSH" "$DGX_DIR"
ssh "${SSH_ARGS[@]}" "$DGX_SSH" "mkdir -p '$DGX_DIR'"
ssh "${SSH_ARGS[@]}" "$DGX_SSH" \
  "if test -f '$DGX_DIR/infra/.env' && test -f '$DGX_DIR/infra/docker-compose.yml'; then cd '$DGX_DIR' && $compose --profile jobs run --rm backup; fi"
rsync -az \
  --exclude '.DS_Store' \
  --exclude '.git/' \
  --exclude '.venv/' \
  --exclude '**/__pycache__/' \
  --exclude '*.pyc' \
  --exclude 'backend/.env' \
  --exclude 'backend/data/' \
  --exclude 'frontend/.env.local' \
  --exclude 'frontend/.next/' \
  --exclude 'frontend/node_modules/' \
  --include '.env.example' --include '.env.dgx.example' --exclude '.env*' \
  -e "${RSYNC_SSH[*]}" \
  "$ROOT_DIR/" "$DGX_SSH:$DGX_DIR/"

ssh "${SSH_ARGS[@]}" "$DGX_SSH" \
  "cd '$DGX_DIR' && test -f infra/.env || cp infra/.env.dgx.example infra/.env"
ssh "${SSH_ARGS[@]}" "$DGX_SSH" \
  "cd '$DGX_DIR' && $compose --profile jobs config --quiet"
ssh "${SSH_ARGS[@]}" "$DGX_SSH" \
  "cd '$DGX_DIR' && $compose build $targets"
ssh "${SSH_ARGS[@]}" "$DGX_SSH" \
  "cd '$DGX_DIR' && $compose up -d --wait --wait-timeout 180"
ssh "${SSH_ARGS[@]}" "$DGX_SSH" \
  "curl -fsS http://127.0.0.1:8083/api/ready"

printf '\nHearthline is healthy on DGX loopback. One-time tailnet publication:\n'
printf '  sudo tailscale serve --bg --https=8446 http://127.0.0.1:8083\n'
