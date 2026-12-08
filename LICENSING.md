# Licensing policy

## Current status: private release candidate

No public license is granted for the Agent Ontology server source in this snapshot. Access to this private repository does not grant permission to redistribute the server source. Keep it private until the relevant rights holders have authorized publication and licensing of the exact source to be released.

## Planned license: Apache-2.0

[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) is the planned license for the project-owned server code, subject to written authorization from the relevant rights holders. This policy does not apply that license. Once authorization is recorded, add the official Apache 2.0 text as the root `LICENSE`, confirm the correct copyright attribution, preserve any applicable third-party notices, and update the README. A repository visibility change is a separate decision.

## Third-party components

| Component | License and distribution |
| --- | --- |
| Pretendard and JetBrains Mono | Bundled fonts retain SIL Open Font License 1.1. Keep the [Pretendard notice](backend-fastapi/static/admin/fonts/Pretendard-OFL.txt) and the [JetBrains Mono notice](backend-fastapi/static/admin/fonts/JetBrainsMono-OFL.txt) with the fonts. |
| Nemo v0.10.1 | Downloaded separately, not bundled. Upstream offers [Apache-2.0](https://github.com/knowsys/nemo/blob/v0.10.1/LICENSE-APACHE) or [MIT](https://github.com/knowsys/nemo/blob/v0.10.1/LICENSE-MIT). |
| Python dependencies | Installed separately by the quickstart and governed by their own terms. Review the actual packaged contents and retain applicable notices before distributing a bundled release or container image. |

See the [public release checklist](RELEASE-CHECKLIST.md) for the remaining release checks.
