# Public release checklist

This repository is a private staging snapshot. Do not make it public until the items below are resolved.

- [x] Document the [licensing policy](LICENSING.md): no public license is currently granted; Apache-2.0 is planned subject to authorization.
- [ ] Obtain and record permission from the relevant rights holders to publish and license the exact server source. Then add the root license and confirm copyright and third-party notices before release.
- [ ] Review the exact files and commit history that will become public. Keep internal documentation, deployment details, credentials, customer data, and private dependencies out.
- [x] Verify the loopback-only quickstart with a new SQLite store and the official Nemo binary.
- [x] Verify the clean-checkout Linux quickstart on Ubuntu 24.04 x86_64 ([private verification run](https://github.com/jiwonp7747/agent-ontology/actions/runs/47973228693)): locked install, Nemo checksum, fresh SQLite, and three smoke endpoints passed.
- [ ] Verify the quickstart from a clean clone on macOS. The first staging check ran on Apple Silicon macOS.
- [ ] If including a container build, build it without access to private registries and verify the same smoke endpoints. No container build is included in this snapshot.
- [ ] Before changing visibility, review repository settings and any new issues, run logs, branches, tags, or artifacts for information that should stay private.
