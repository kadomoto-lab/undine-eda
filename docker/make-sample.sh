#!/usr/bin/env bash
# Makes the image's sample project `demo` (Dockerfile): library mylib with the inverter of the tutorial, from the
# repository's examples: its schematic, symbol and testbench (examples/make_inverter.py), then, through a server
# started here, its layout generated from the schematic, hand-routed and checked with LVS (examples/route_inverter.py).
# Needs no network. Runs as the image's user, into $UNDINE_ROOT.
set -euo pipefail
ex=/opt/undine/examples
port=8799

undine new demo --pdk sky130A
python "$ex/make_inverter.py" demo mylib

undine serve --port "$port" > /tmp/sample-serve.log 2>&1 &
pid=$!
trap 'kill $pid 2>/dev/null || true' EXIT
for _ in $(seq 120); do
  curl -fsS "http://127.0.0.1:$port/api/health" > /dev/null 2>&1 && break
  kill -0 $pid 2>/dev/null || { cat /tmp/sample-serve.log; exit 1; }
  sleep 1
done
out=$(python "$ex/route_inverter.py" demo mylib "http://127.0.0.1:$port")
echo "$out"
grep -q '^done' <<<"$out" || { echo "LVS of the sample inverter did not finish" >&2; cat /tmp/sample-serve.log; exit 1; }
kill $pid
wait $pid || true
trap - EXIT
rm -f /tmp/sample-serve.log
