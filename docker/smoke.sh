#!/usr/bin/env bash
# Smoke test of the image (.github/workflows/docker.yml): it starts, serves the UI and its two projects (the sample
# `demo` and `sky130_ip`), its command line works, `undine call` reaches the server over MCP, a changeset opens on
# the shipped sky130_ip (its clone is set up for Undine: git-setup) and is discarded again, and a cell of sky130_ip
# meets its specs in the image's simulator. Usage: docker/smoke.sh IMAGE [docker|podman]
set -euo pipefail
image=$1; docker=${2:-docker}; name=undine-smoke; port=18700
trap '$docker logs $name 2>&1 | tail -50 || true; $docker rm -f $name >/dev/null 2>&1 || true' EXIT
$docker run -d --name $name -p 127.0.0.1:$port:8700 "$image"
for _ in $(seq 90); do curl -fsS http://127.0.0.1:$port/api/health 2>/dev/null && break; sleep 2; done; echo
curl -fsS http://127.0.0.1:$port/api/health | grep -q '"mcp":true'
curl -fsS http://127.0.0.1:$port/api/projects | grep -q '"demo"'
curl -fsS http://127.0.0.1:$port/api/projects | grep -q '"sky130_ip"'
curl -fsS http://127.0.0.1:$port/ | grep -qi '<!doctype html'
$docker exec $name undine doctor
$docker exec $name undine call list_cells --project demo | grep -q tb_inv
$docker exec $name undine call list_cells --project sky130_ip | grep -q '"ana_ota_5t"'
$docker exec $name undine call list_cells --project sky130_ip | grep -q '"dig_cpu_rv32i"'
# a changeset on the shipped git clone sky130_ip: opening it needs Undine's merge driver in the clone's config (the
# Dockerfile's `undine git-setup sky130_ip`; refused as not_set_up without it). It is a branch of the clone. Ending the
# CLI's session lets go of its writing (and the next `undine call` starts a session with no changeset); a person then
# discards it, which leaves only its record
ip=/home/undine/undine-projects/sky130_ip
cs=$($docker exec $name undine call open_changeset --project sky130_ip title=smoke | python3 -c '
import json, sys
d = json.load(sys.stdin)
assert d.get("id") and d.get("branch"), d
print(d["id"])
')
curl -fsS http://127.0.0.1:$port/api/p/sky130_ip/changesets | grep -q "\"$cs\""
$docker exec $name git -C $ip rev-parse -q --verify "refs/heads/undine/sky130_ip/$cs" >/dev/null
$docker exec $name undine session end >/dev/null
curl -fsS -X POST http://127.0.0.1:$port/api/p/sky130_ip/changesets/$cs/discard >/dev/null
test "$($docker exec $name git -C $ip status --porcelain)" = "?? changesets/$cs.json"
# every spec of the 5T OTA measured and met: check_specs' summary `met` is "<met>/<specs>" and counts only status
# "met" (not "not met", "not measured" or "not fully measured"), and nothing is still running or failed
$docker exec $name undine call check_specs --project sky130_ip lib=sky130_ana_ip cell=ana_ota_5t | python3 -c '
import json, sys
d = json.load(sys.stdin)
m, n = d["met"].split("/")
bad = [(s.get("id"), s.get("status")) for s in d["specs"] if s.get("status") != "met"]
pending, failures = d.get("pending"), d.get("failures")
assert int(n) > 0 and m == n and not pending and not failures, \
    f"ana_ota_5t: {m}/{n} met, {bad}, pending {pending}, failures {failures}"
'
$docker exec $name pixi run python -c 'import undine'
echo "smoke test passed"
