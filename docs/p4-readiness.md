# P4 readiness

This is a readiness checklist against the P4 assignment brief supplied for this project. It distinguishes what is already present in the uploaded branch from what still needs a design, implementation, or measured evidence. It is not the final P4 artifact.

## Submission requirements

The P4 artifact must include:

- Team/system name, logo, and system description.
- Component-and-Connector, Deployment, Layered, and Decomposition views, with descriptions.
- Security scenarios, tactics, and patterns.
- Performance scenarios, tactics, patterns, test analysis, and results.
- Reliability scenarios, tactics, and patterns.
- One interoperability scenario, tactics, and patterns.
- Markdown source and exported PDF, named according to the assignment instructions (`p4_X.md` and `p4_X.pdf`).

The brief gives December 14, 2026 as the submission deadline and December 15, 2026 for the presentation.

## Functional completeness

The team must define the required functional scope for P4. Create a feature checklist from the agreed requirements, map each requirement to the responsible component and user flow, and record implementation and test evidence. The supplied brief leaves the exact functional scope to the team, so this document does not invent that list.

## Required scenarios and current branch status

| P4 requirement | Required pattern / scope | Status in `lina-work` | What is still needed |
|---|---|---|---|
| Performance scenario 1 | Load Balancer Pattern and performance testing | Not implemented as a load-balancing deployment in the inspected Compose file | Define the scenario, select the load-balancer design, implement it, and measure distribution/latency/throughput/failure behavior |
| Performance scenario 2 | Another team-defined performance/scalability pattern | Not selected in the inspected branch | Team decision, quality-attribute scenario, implementation, and performance evidence |
| Reliability scenario 1 | Replication Pattern: Hot, Warm, or Cold Spare | No replication topology found in the inspected Compose file | Select a spare strategy, define failover behavior and recovery objectives, implement, and test it |
| Reliability scenario 2 | Service Discovery Pattern | Docker Compose service-name DNS is used; no separate service registry or HA discovery service is present | Decide whether Compose DNS meets the course's pattern requirement; otherwise implement and test a dedicated solution |
| Reliability scenario 3 | Cluster Pattern | No multi-node cluster deployment found in the inspected Compose file | Define cluster membership, coordination, failure handling, deployment, and tests |
| Reliability scenario 4 | One team-defined reliability pattern | Not selected in the inspected branch | Team decision, scenario, implementation, and failure/recovery evidence |
| Interoperability | One interoperability scenario | Existing REST/JSON, WebSocket, and RabbitMQ integrations exist; no formal P4 scenario is documented | Choose a concrete cross-component or client integration boundary and document compatibility requirements, tactics, pattern, and verification |

## Existing material that can be reused

- `docs/architecture.md` contains the current C&C, Deployment, Layered, and Decomposition descriptions for the supplied branch.
- `docs/security.md` consolidates the current security architecture and the recorded P3 security evidence.
- `docs/testing-performance.md` summarizes the tracked k6 suite and its recorded results.
- `backend/documentation.md` and the component-specific documentation contain more detailed service contracts. Those contracts should be checked against the implementation before they are copied into the P4 artifact.
- `docs/gateways-orquestadores-implementado.pdf`, `docs/pruebas-app-android-gateway-movil.pdf`, `docs/app-android-partida-local-y-borrado.pdf`, `docs/escenarios-seguridad-reverse-proxy.pdf`, and `docs/evidencias/` preserve implementation and test evidence.

## Security carry-forward

The assignment says the P3 security scenarios must be ensured again during the reliability redesign. Carry forward:

- Reverse Proxy.
- Network Segmentation.
- Rate Limiting.
- Secure Channel (TLS) with WAF.

For every P4 pattern, verify that it does not create a direct path around the WAF, expose backend ports, weaken internal certificate verification, bypass authentication, or remove rate limiting.

## Evidence rules for the final artifact

For every scenario, keep these states separate:

1. **Proposed:** included in an architecture proposal but not present in code/configuration.
2. **Implemented:** visible in source code or deployment configuration.
3. **Tested:** a test or experiment has been run, with its setup and results recorded.
4. **Verified in the integrated runtime:** the feature has been tested in the running system, not only with mocks or static checks.

Do not present a proposal as implementation, a passing unit test as end-to-end verification, or a result from the older branch as a result from the current P4 design.

## Immediate P4 work order

1. Agree on the two performance patterns and four reliability patterns as a team.
2. Define each quality-attribute scenario before implementation, including stimulus, environment, response, and measurable response target.
3. Choose which existing service is the first candidate for replication, load balancing, discovery, and clustering. Identify stateful components and data-consistency constraints before adding replicas.
4. Define the interoperability boundary and its compatibility requirements. Existing candidates include gateway-to-service REST/JSON, game WebSockets, or RabbitMQ event contracts.
5. Implement one pattern at a time and add repeatable tests that demonstrate the intended quality attribute.
6. Re-run the P3 security checks after every change to ingress, routing, identity, networks, or certificates.
7. Update the views and produce the final P4 Markdown/PDF pair only when the architecture and evidence agree.
