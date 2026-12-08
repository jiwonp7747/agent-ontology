#!/bin/sh
# Verify an isolated loopback instance using public dependencies only.
set -eu
: "${NMO_BIN:?Set NMO_BIN to the absolute path to Nemo v0.10.1 nmo binary}"
test -x "$NMO_BIN"
case "$NMO_BIN" in /*) ;; *) echo "NMO_BIN must be absolute" >&2; exit 2;; esac
"$NMO_BIN" --version
port=${SMOKE_PORT:-18457}
base="http://127.0.0.1:$port"
if curl -s --max-time 1 "$base/healthz" >/dev/null; then
  echo "Port $port already responds to HTTP; choose a different SMOKE_PORT" >&2
  exit 2
fi
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root/backend-fastapi"
uv sync --locked --no-dev
scratch="$(mktemp -d)"
mkdir "$scratch/data"
env -i PATH="$PATH" HOME="$HOME" STORE_BACKEND=sqlite \
  ONTOLOGY_DATA_DIR="$scratch/data" ONTOLOGY_SEARCH_INDEX_DIR="$scratch/search" \
  ONTOLOGY_HOST=127.0.0.1 ONTOLOGY_PORT="$port" AUTH_ENABLED=false \
  RDF_NMO_PATH="$NMO_BIN" .venv/bin/python -m app >"$scratch/server.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; rm -rf "$scratch"' EXIT
i=0
until curl -fs --max-time 2 "$base/healthz"; do
  i=$((i + 1))
  if [ "$i" -ge 20 ] || ! kill -0 "$pid" 2>/dev/null; then cat "$scratch/server.log" >&2; exit 1; fi
  sleep .5
done
printf '\n'
curl -fsS --max-time 10 "$base/readyz"
printf '\n'
curl -fsS --max-time 10 "$base/api/ontology/types"
printf '\n'
