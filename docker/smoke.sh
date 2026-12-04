#!/usr/bin/env bash
# Smoke test of the image (.github/workflows/docker.yml): it starts, serves the UI and the sample project, its command
# line works, and `undine call` reaches the server over MCP. Usage: docker/smoke.sh IMAGE [docker|podman]
set -euo pipefail
image=$1; docker=${2:-docker}; name=undine-smoke; port=18700
trap '$docker logs $name 2>&1 | tail -50 || true; $docker rm -f $name >/dev/null 2>&1 || true' EXIT
$docker run -d --name $name -p 127.0.0.1:$port:8700 "$image"
for _ in $(seq 90); do curl -fsS http://127.0.0.1:$port/api/health 2>/dev/null && break; sleep 2; done; echo
curl -fsS http://127.0.0.1:$port/api/health | grep -q '"mcp":true'
curl -fsS http://127.0.0.1:$port/api/projects | grep -q '"demo"'
curl -fsS http://127.0.0.1:$port/ | grep -qi '<!doctype html'
$docker exec $name undine doctor
$docker exec $name undine call list_cells --project demo | grep -q tb_inv
$docker exec $name pixi run python -c 'import undine'
echo "smoke test passed"
