#!/usr/bin/env bash
# /usr/local/bin/pixi in the image (Dockerfile). The image has no pixi: Undine's environment is always active, so the
# docs' `pixi run <command>` runs the command itself, and their tasks map to what they do here.
set -euo pipefail
note() { echo "pixi (Undine image): $*" >&2; }
[ "${1:-}" = run ] || { note "there is no pixi in this image; its environment is already active, so run commands" \
  "directly (\`undine ...\`, \`python ...\`). The repository's examples are in /opt/undine/examples."; exit 1; }
shift
while [ $# -gt 0 ]; do                      # pixi run's own options
  case "$1" in
    --frozen|--locked|--clean-env|-q|--quiet|-v|--verbose) shift ;;
    -e|--environment|--manifest-path) shift 2 ;;
    --) shift; break ;;
    *) break ;;
  esac
done
[ $# -gt 0 ] || { note "pixi run needs a command"; exit 2; }
case "$1" in
  serve|dev)
    note "the server already runs in this container (http://localhost:8700, MCP on); nothing to start"; exit 0 ;;
  doctor) shift; exec python -m undine doctor "$@" ;;
  mcpb)   shift; exec python -m undine mcpb "$@" ;;
  pdk)    shift; exec python -m undine pdk enable sky130 "$@" ;;
  web|ngspice|osdi)
    note "\`$1\` builds part of Undine; in this image that was done when the image was built"; exit 0 ;;
esac
exec "$@"
