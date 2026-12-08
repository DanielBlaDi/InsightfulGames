# Testing and performance

This file records where the current automated tests live, how to run the main suites, and what the performance result files in this branch report. Test results below are taken from tracked repository files; this documentation refresh did not execute the test suites or rerun the load tests.

## Test commands

Run commands from the repository root unless a component directory is specified.

### Python

```bash
cd backend/api-gateway
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

```bash
cd backend/api-gateway-mobile
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

```bash
cd backend/tutor-component
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

### Frontend

```bash
cd frontend
npm ci
npm test
npm run build
npm run lint
```

### Go

```bash
cd backend/multiplayer-component
go test ./...
```

### Java

Game Logic and Timeout Worker use Gradle wrappers:

```bash
cd backend/GameLogic
./gradlew test
```

```bash
cd backend/timeout-worker
./gradlew test
```

Auth and Profile/Stats use Maven:

```bash
cd backend/auth-component
mvn test
```

```bash
cd backend/profile-stats-component
mvn test
```

On Windows, use the corresponding `gradlew.bat` wrapper in PowerShell. The exact test command for a component should be checked against its own build descriptor if its build setup changes.

## TLS and network checks

Static TLS/WAF configuration validation (does not require Docker):

```bash
python -m pip install crossplane pyyaml
python backend/reverse-proxy/secure-channel/validar_config.py
```

Runtime TLS/WAF verification requires a running stack. It trusts `certs/ca-desarrollo.crt`, the copy of the development CA left by `iniciar.cmd` / `bash iniciar.sh`; set `TLS_CA_FILE` to use another CA file:

```powershell
python -m pip install "websockets<14"
python backend\reverse-proxy\secure-channel\verificar_canal_seguro.py
```

Network segmentation verification requires Docker and a running stack:

```bash
python backend/network-segmentation/probar_subredes.py
```

## Performance test design

The k6 suite is in `performance/k6/`, the runner is `performance/ejecutar.ps1`, and the summaries are under `performance/resultados/`.

The recorded suite includes:

- **Smoke:** 1 web and 1 mobile virtual user.
- **Load:** ramps to and sustains 40 virtual users.
- **Stress:** steps through 50, 100, 200, and 300 virtual users.
- **Spike:** rises from 10 to 200 virtual users over 10 seconds, holds, and returns to 10.
- **Bot/WebSocket:** tests 1, 2, 4, 8, and 12 concurrent games against Botcito.
- **Login limit:** sends 20 login attempts per second from one IP to exercise the reverse-proxy rate limit. A matching `login-resumen.json` is not present in the supplied snapshot, so no result is reported for this scenario here.

The mixed web/mobile scenario uses the same WAF HTTPS entry points as real clients. The source report says 60% of virtual users exercise web flows and 40% use the mobile API, with 1–3 second pauses between actions. The report explicitly excludes online multiplayer load, tutor analysis load, frontend asset downloads, and the Android UI.

## Recorded performance results

These values are read from the committed k6 summary JSON files in this branch. They describe the recorded run, not a general capacity guarantee.

| Scenario | Peak VUs | Requests | Failed HTTP requests | Checks passed | p95 HTTP request time |
|---|---:|---:|---:|---:|---:|
| Smoke | 2 | 99 | 0% | 100% | 719 ms |
| Load | 40 | 9,810 | 0.316% | 99.61% | 417 ms |
| Stress | 300 | 61,749 | 1.466% | 98.49% | 3,435 ms |
| Spike | 200 | 12,687 | 0% | 100% | 127 ms |

Bot/WebSocket summary:

- 12 concurrent virtual users.
- 709 HTTP requests with a 0% failed-request rate.
- 356 checks passed, 0 failed.
- `ws_jugada_aplicada` p95: approximately 67.7 ms; p99: approximately 579.4 ms.

The stress scenario does not meet the recorded SLOs of less than 1% failed requests and more than 99% successful checks. The load scenario meets those aggregate thresholds in the summary file, but its p99 and maximum request times show long-tail delays that should not be hidden by the p95 alone.

## Test environment and limitations

The report's environment note says the application and load generator ran on the same laptop, with approximately 2 GB of free RAM at the beginning of the run. The report observed Windows paging affecting the Docker virtual machine and producing pauses of several seconds. Treat those results as measurements of that specific machine and run, not as a clean server-capacity benchmark.

The tracked `performance/resultados/ventanas.json` contains run timestamps and exit codes. The committed summaries include smoke, load, stress, spike, and bot scenarios; the login summary is missing. The source runner has a login scenario, but its result is not present in this snapshot.

## Reproduce the performance suite

Requirements:

- k6.
- Python with `psutil`.
- A running Compose stack with the development CA trusted by the host.

On Windows PowerShell:

```powershell
winget install GrafanaLabs.k6
python -m pip install psutil
.\iniciar.cmd        # starts the stack and trusts the development CA (docs/deployment.md)
.\performance\ejecutar.ps1
```

The full suite takes approximately 40 minutes according to the runner documentation. Selected scenarios can be passed with `-Pruebas`, for example:

```powershell
.\performance\ejecutar.ps1 -Pruebas humo,carga
```

The runner refreshes its performance users before each scenario. Do not publish the generated user tokens or raw request files. Review `performance/informe_texto.py` after a new run because its explanatory analysis was written for the November 24, 2026 run and does not automatically update when the JSON metrics change.
