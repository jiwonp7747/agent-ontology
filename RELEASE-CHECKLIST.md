# Public release checklist

This repository is a private staging snapshot. Do not make it public until the items below are resolved.

- [ ] Confirm permission to publish the selected source and choose a license. No license for the server is granted by this staging repository. Third-party notices, including the bundled font notice, remain in place.
- [ ] Review the exact files and commit history that will become public. Keep internal documentation, deployment details, credentials, customer data, and private dependencies out.
- [x] Verify the loopback-only quickstart with a new SQLite store and the official Nemo binary.
- [ ] Verify the quickstart from a clean clone on Linux and macOS. The first staging check was on Apple Silicon macOS.
- [ ] If including a container build, build it without access to private registries and verify the same smoke endpoints. No container build is included in this snapshot.
- [ ] Before changing visibility, review repository settings and any new issues, run logs, branches, tags, or artifacts for information that should stay private.
