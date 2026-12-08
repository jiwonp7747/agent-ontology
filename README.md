# Agent Ontology

A standalone ontology server for agents, with REST and MCP interfaces. It stores types, properties, relationships, and competency questions (CQs), and supports reviewing proposed RDF vocabulary and fact changes before applying them.

## License

This is a private release candidate. The server source does not have a public license yet. See the [licensing policy](LICENSING.md) for the planned Apache-2.0 release and third-party terms.

## Start locally

You need Python 3.12, [uv](https://docs.astral.sh/uv/), and the `nmo` binary from [Nemo v0.10.1](https://github.com/knowsys/nemo/releases/tag/v0.10.1). Download the binary archive for your system and its matching checksum from the release page. Verify the checksum before extracting it.

```sh
cd backend-fastapi
uv sync --locked --no-dev
data_dir="$(mktemp -d)"
STORE_BACKEND=sqlite \
  ONTOLOGY_DATA_DIR="$data_dir" \
  ONTOLOGY_SEARCH_INDEX_DIR="$data_dir/search" \
  ONTOLOGY_HOST=127.0.0.1 ONTOLOGY_PORT=8000 \
  AUTH_ENABLED=false RDF_NMO_PATH=/absolute/path/to/nmo \
  uv run --locked --no-dev python -m app
```

In another terminal:

```sh
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
```

This quickstart disables authentication **only for a loopback-bound demo**. Do not expose this process or its port to other machines. Authentication is enabled by default. For a shared setup, configure a trusted JWKS issuer and audience before binding to any non-loopback interface.

## Interfaces

- REST: `/api/ontology/` for metadata and graph browsing, `/api/ontology/questions/` for CQs, and `/api/ontology/rdf/` for RDF proposals and review.
- MCP: `/mcp` exposes ontology tools. Tool availability depends on the auth configuration.
- SQLite is sufficient for the local quickstart. Running queries against an external data source is separate from the server's own storage.

## Smoke test

From the repository root, run
`NMO_BIN=/absolute/path/to/nmo ./scripts/smoke-local.sh`.
It launches the app on loopback with a fresh SQLite store and checks liveness,
readiness and the ontology types endpoint. No existing database is used.
