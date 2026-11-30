# Change log

*/g-drive/docs/Requisitos project prototipo 1.docx*\
A very deprecated doc that describes a sketch of the requirements and implementation technologies. I took the information that was still valid, updated it to the current implementation, and integrated it with the main docs for *Prototype 4*.

*/.env.example*
- I translated the explanatory comments and headings to English. I did not rename environment variables.
- I changed the documentation reference from `docs/secure-channel-tls.md` to `docs/deployment.md`.
- I clarified that the public WAF certificate and internal proxy certificates are generated on the host and mounted read-only.
- I clarified that the internal CA certificate is mounted, but its private key must not be mounted into the containers.
- I updated the internal certificate-generation script path to use lowercase `backend/`.
- I clarified the web and Android HTTPS entry points, cookie security, WebSocket origin matching, database variables, Stockfish version, and optional worker/profile settings.
- I did not add credentials, certificate files, or private-key contents.

*/README.md*
- I cleaned up the Markdown formatting, wording, and organization of the contents, and updated deprecated information (such as the URL used to access the app locally).
- I removed repeated information (such as listing the commands to check correctness multiple times).
- I fixed inconsistencies (such as assuring that the app can be accessed with the accounts provided by default, when the users database is actually empty when first created).
- I fixed the inconsistent mix of English and Spanish and defaulted to English.
- I kept the project README short and focused on setup and use.
- I updated the local access URLs to match the Compose ports in this branch.
- I added the host-side certificate requirement and linked to the deployment guide.
- I consolidated the Compose validation, startup, status, logs, and shutdown commands.
- I clarified that only the WAF services publish host ports.
- I clarified that a newly created database is empty and users need to register instead of relying on default demo accounts.
- I added the Android emulator access details and links to the project documentation.
- I removed repeated setup and security explanations that are covered in the linked docs.

*/CLAUDE.md*
- Dunno what it does deleted it

*/docs/architecture.md*
- I added a system overview and component/connector diagram covering the browser, Android app, WAFs, reverse proxies, gateways, backend services, workers, databases, and RabbitMQ.
- I added component responsibility tables and described the web and Android request paths separately.
- I documented the deployment networks, exposed ports, layered view, and decomposition view.
- I separated patterns that are visible in this branch from P4 patterns that are not yet evidenced.

*/docs/deployment.md*
- I added the host prerequisites, `.env` setup, required variables, and local port mapping.
- I documented the public and internal certificate roles, expected paths and SANs, and host-side certificate generation for this branch.
- I added startup, verification, log inspection, shutdown, Android emulator, and physical-device instructions.
- I added troubleshooting and secret-handling notes.

*/docs/security.md*
- I consolidated the WAF and reverse-proxy configuration, TLS boundaries, certificate handling, HTTP methods, route protection, header handling, rate limits, HSTS, and network segmentation.
- I described which controls are enforced at the WAF, reverse-proxy, and gateway layers.
- I summarized the existing security test reports and marked them as historical evidence rather than tests rerun during this refresh.

*/docs/testing-performance.md*
- I consolidated the test commands for Python, frontend, Go, Java, TLS/WAF, and network-segmentation checks.
- I documented the existing k6 smoke, load, stress, spike, bot/WebSocket, and login-limit scenarios.
- I summarized the recorded performance measurements and noted the missing login summary.
- I added the test-environment limitations and reproduction commands.

*/docs/p4-readiness.md*
- I turned the P4 assignment requirements into a checklist covering performance/scalability, reliability, interoperability, security carry-forward, and artifact contents.

*/backend/GameLogic/src/test/java/chess/CreationIdempotencyHTTPTests.java*
- I changed the Multiplayer service source-path reference in a test comment from `Backend/` to `backend/`.

*/backend/GameService/README.md*
- I changed the web-gateway and shared-orchestration path references from `Backend/` to `backend/`.

*/backend/analysis-worker/README.md*
- I changed five old path references: the component directory, repository-tree example, `cd` command, Docker build context, and component ownership path.

*/backend/api-gateway/conftest.py*
- I changed the shared-orchestration path in the test configuration docstring to lowercase `backend/`.

*/backend/api-gateway-mobile/README.md*
- I changed the shared-orchestration path, local directory command, and Docker build path/context to lowercase `backend/`.

*/backend/api-gateway-mobile/conftest.py*
- I changed the shared-orchestration path in the test configuration docstring to lowercase `backend/`.

*/backend/api-gateway-mobile/main.py*
- I changed the shared-orchestration source path in the module docstring to lowercase `backend/`.

*/backend/auth-component/READMEAPI.md*
- I changed the SQL initialization-script path from `Databases/auth/` to `database/auth/`.

*/backend/auth-component/src/test/resources/application-test.yaml*
- I changed the test-profile comment and H2 schema initialization path to `database/auth/01-init.sql`.

*/backend/botcito-component/README.md*
- I changed three source/working-directory references for GameService, the Botcito component, and the web gateway to lowercase `backend/`.

*/backend/documentation.md*
- I changed two component-location and working-directory references to lowercase `backend/`.

*/backend/multiplayer-component/README.md*
- I changed the web-gateway and shared-orchestration path references to lowercase `backend/`.

*/backend/network-segmentation/probar_subredes.py*
- I changed the example command path in the script docstring to `backend/network-segmentation/`.

*/backend/profile-stats-component/README.md*
- I changed five database and component paths: the schema source, test command, Compose build context, and database volume mount references.

*/backend/profile-stats-component/src/main/resources/application.yaml*
- I changed the schema-source comment from `Databases/profile/` to `database/profile/`.

*/backend/profile-stats-component/src/test/java/com/prototipo/profile/ProfileStatsIntegrationTest.java*
- I changed the H2 integration-test comment to reference `database/profile`.

*/backend/profile-stats-component/src/test/resources/application-test.yaml*
- I changed the test-profile comment and H2 schema initialization path to `database/profile/01-init.sql`.

*/backend/reverse-proxy/escenarios/README.md*
- I changed the working-directory command to `backend/reverse-proxy/escenarios`.

*/backend/reverse-proxy/secure-channel/generar_certs_internos.py*
- I changed both certificate-generation command examples to use lowercase `backend/`.

*/backend/reverse-proxy/secure-channel/validar_config.py*
- I changed the static TLS/WAF validator command example to use lowercase `backend/`.

*/backend/reverse-proxy/secure-channel/verificar_canal_seguro.py*
- I changed both runtime TLS verification command examples to use lowercase `backend/`.

*/backend/tutor-component/README.md*
- I changed the Mongo initialization-script path, Tutor Docker build context, repeated database-init reference, and web-gateway path to lowercase `backend/`.

*/frontend/src/multiplayer/types.ts*
- I changed the Multiplayer service path in the technical-contract comment from `Backend/` to `backend/`.

*/mobile/README.md*
- I updated the deployment-guide link.
- I clarified that the 2026-11-21 emulator walkthrough is historical evidence and does not verify the current TLS/WAF configuration.
- I updated the mobile-gateway README path and the Game Logic wrapper path to lowercase `backend/`.

*/mobile/app/src/main/java/com/insightfulgames/app/ui/theme/Theme.kt*
- I changed the design-document path in the palette comment from `Frontend/` to `frontend/`.
