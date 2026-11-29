# Documentation disposition

This is the file-by-file cleanup plan for the supplied `lina-work` snapshot. The replacement files in this refresh package are intended to be copied into the repository at the same relative paths.

## Replace

| Existing file | Action | Replacement in this package |
|---|---|---|
| `README.md` | Replace. The old version still contains HTTP access instructions and uppercase `Backend/` references. | `README.md` |
| `CLAUDE.md` | Replace. Development commands and directory references use old path casing. | `CLAUDE.md` |
| `.env.example` | Replace. Translate comments, point to the active deployment guide, and provide local entry-port examples without adding secrets. | `.env.example` |
| `mobile/README.md` | Apply lowercase path corrections and keep Android-specific instructions. | `mobile/README.md` |
| `backend/api-gateway-mobile/README.md` | Apply lowercase path corrections to commands and shared-package references. | `backend/api-gateway-mobile/README.md` |
| `backend/reverse-proxy/secure-channel/validar_config.py` | Replace the stale `Backend/` path constants with `backend/`. The current script would otherwise search for directories that no longer exist after the rename. | `backend/reverse-proxy/secure-channel/validar_config.py` |
| `backend/auth-component/src/test/resources/application-test.yaml` | Change the schema script path from `Databases/` to the actual `database/` directory. | `backend/auth-component/src/test/resources/application-test.yaml` |
| `backend/profile-stats-component/src/test/resources/application-test.yaml` | Change the schema script path from `Databases/` to the actual `database/` directory. | `backend/profile-stats-component/src/test/resources/application-test.yaml` |
| Other retained source comments and technical references | Correct stale `Backend/`, `Frontend/`, and `Databases/` path casing where those files remain active. | Corresponding paths in this package |

## Add

| New file | Purpose |
|---|---|
| `docs/architecture.md` | Current C&C, Deployment, Layered, and Decomposition views, with patterns and limitations |
| `docs/deployment.md` | One current Compose/TLS setup and run guide |
| `docs/security.md` | Consolidated WAF, TLS, proxy, segmentation, and security evidence |
| `docs/testing-performance.md` | Test commands, tracked performance results, and limitations |
| `docs/p4-readiness.md` | P4 requirement checklist and genuine implementation gaps |
| `docs/documentation-disposition.md` | Cleanup instructions and source preservation rules |
| `team_changes.md` | Team-facing summary of the documentation and repository changes |

## Archive, then remove from active documentation

Move these files to `docs/archive/` before removing them from their current active locations. Do not destroy the archived copies until the team has confirmed that no unique requirement, API contract, or evidence is needed.

| Existing file | Why it should leave the active documentation set |
|---|---|
| `DEPLOYMENT_HANDOFF.md` | Describes a deployment state that is superseded by the current root Compose configuration. |
| `DOCKER_DEPLOYMENT.md` | Overlaps with deployment instructions and includes older component/path assumptions. |
| `docs/verificacion-docker.md` | Explicitly describes the pre-WAF / pre-Secure-Channel setup. |
| `docs/rediseno-gateways-orquestadores.pdf` | Proposal stating no code had been changed; superseded as a description of current state by the implementation report. |
| `docs/integracion-auth-profile-frontendB.md` | Earlier integration snapshot with mock/H2 and pre-redesign assumptions. |
| `docs/frontend-vike.md` | Older standalone frontend snapshot with uppercase directory paths; its still-valid facts are summarized in the architecture documentation. |
| `docs/proxy-inverso.md` | Detailed earlier proxy note; the current controls are consolidated in `docs/security.md`. |
| `docs/secure-channel-tls.md` | Detailed earlier procedure and evidence; use `docs/deployment.md` and `docs/security.md` as the active guides after checking the original before archiving. |

## Keep as evidence or technical reference

Do not delete these files:

- `Prototype_3.md` and the submitted P3 PDF: preserve the exact submitted version and its editable source as the historical record.
- P3 and P4 requirement PDFs: preserve the assignment source.
- `docs/gateways-orquestadores-implementado.pdf`: gateway redesign implementation evidence.
- `docs/pruebas-app-android-gateway-movil.pdf`: Android/backend integration test evidence.
- `docs/app-android-partida-local-y-borrado.pdf`: Android feature/status evidence.
- `docs/escenarios-seguridad-reverse-proxy.pdf`: reverse-proxy security scenario evidence.
- `docs/evidencias/`: TLS/WAF result data and evidence PDF.
- `backend/documentation.md`: keep as a detailed API/contract reference until its endpoints and messages have been reconciled against source code.
- Component-level READMEs under `backend/`, `frontend/`, `mobile/`, and `database/`: keep where they describe component-specific setup or contracts; update their paths when needed.
- `compose.yaml`, `.env.example`, Dockerfiles, migrations, tests, and source code: these are implementation/configuration inputs, not obsolete documentation.

## Do not delete automatically

- `wazaaaa.md`: its purpose is not clear from the supplied context. Check its owner/content before deciding.
- `tree.txt`: it is a generated directory snapshot; keep only if the team still uses it, otherwise regenerate it when the repository structure changes.
- Historical PDFs and proposals: archive them; they explain why the design changed even when they are no longer current instructions.

## Sensitive files in the supplied archive

The uploaded ZIP contained a local `.env` and TLS private keys under `certs/`. They are not documentation and must not be committed or redistributed. Treat the keys and any real/reused credentials as exposed: rotate credentials as appropriate, replace the internal CA, reissue the proxy certificates, and replace the edge certificate/key. Keep only `.env.example` and certificate-generation instructions in the repository.
