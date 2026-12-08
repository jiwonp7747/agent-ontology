# Release checklist

- [x] Add the Apache-2.0 license for the server source and document the [third-party license terms](LICENSING.md). Keep the original bundled font notices.
- [x] Review published files, reachable history, branch and tag inventory, and GitHub Actions logs for private material.
- [x] Verify the quickstart on Ubuntu 24.04 x86_64 ([verification run](https://github.com/jiwonp7747/agent-ontology/actions/runs/47973228693)) and on Apple Silicon macOS. Both checks used the official Nemo v0.10.1, a clean checkout, a fresh SQLite store, and loopback-only HTTP.
- [x] Confirm liveness, readiness, and the ontology types endpoint in both environments.

The checks cover the local SQLite quickstart. They do not cover production authentication, external database backends, or inference correctness. No container image is published here.
