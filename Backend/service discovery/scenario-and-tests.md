# Service Discovery Scenario and Tests

## Quality Attribute Scenario

**Attribute:** reliability; discovery and removal of Game Logic instances.

**Stimulus:** while the system is running, a second Game Logic instance is added, or an existing instance stops responding correctly to `/health` or is stopped.

**Environment:** the InsightfulGames stack is deployed with Docker Compose on one host; the API Gateways, monitor, and Game Logic are connected to `private_back`.

**Expected response:** Compose advertises the current addresses under `game-logic-component`; the monitor probes each IP and publishes only healthy instances. The gateways use a published address. When an instance fails, it is no longer offered in the next monitoring cycle and the remaining instances stay available. If no healthy instance remains, the gateway responds with `503 SERVICES_UNAVAILABLE`.

**Acceptance measure:** when one of two instances is stopped or degraded, the monitor endpoint stops listing it within 5 seconds; the other instance continues responding. After the stopped instance is restarted, it appears again after passing the health check. Record the observed timings; do not report the target as a result until the test has been run.

## Unit Tests

From the repository root, with Python, `pytest`, and the gateway dependencies installed:

```powershell
python -m pytest "backend/service discovery/test_monitor.py" backend/api-gateway/tests/test_upstream.py -q
```

These tests verify that the monitor filters unhealthy or malformed responses and accepts healthy instances, and that the gateway selects a discovered instance or returns a service-unavailable error when the list is empty.

## Compose Integration Test

Requires Docker Compose v2 and a `.env` file configured as described in `docs/deployment.md`. Run from the repository root:

1. Build and start the stack with two Game Logic instances and two monitors:

   ```powershell
   docker compose up --build -d --scale game-logic-component=2 --scale service-discovery-monitor=2
   ```

2. Confirm that Compose is running the replicas and that the services are healthy:

   ```powershell
   docker compose ps game-logic-component service-discovery-monitor api-gateway-component api-gateway-mobile
   ```

3. Query the registry from the container network. Wait up to 5 seconds after startup to allow the first probe:

   ```powershell
   docker compose exec api-gateway-component python -c "import urllib.request; print(urllib.request.urlopen('http://service-discovery-monitor:8088/v1/services/game-logic/instances').read().decode())"
   ```

   Repeat from the mobile gateway:

   ```powershell
   docker compose exec api-gateway-mobile python -c "import urllib.request; print(urllib.request.urlopen('http://service-discovery-monitor:8088/v1/services/game-logic/instances').read().decode())"
   ```

   The response should include two distinct instance URLs. If a replica is still starting, wait until its Compose health check reports `healthy` and query again.

4. Stop one of the replicas. This block selects the first ID reported by Compose:

   ```powershell
   $gameLogicIds = docker compose ps -q game-logic-component
   $failedGameLogicId = $gameLogicIds | Select-Object -First 1
   docker stop $failedGameLogicId
   ```

5. Wait up to 5 seconds and query the endpoint from step 3 again. Only one healthy URL should remain. The following command queries the registry and probes `/health` on each URL it publishes:

   ```powershell
   docker compose exec api-gateway-component python -c "import json,urllib.request; d=json.load(urllib.request.urlopen('http://service-discovery-monitor:8088/v1/services/game-logic/instances')); [(print(u, urllib.request.urlopen(u + '/health').read().decode())) for u in d['instances']]"
   ```

6. Restart the instance and confirm that it returns to the registry after passing its health check:

   ```powershell
   docker start $failedGameLogicId
   docker compose ps game-logic-component
   ```

   Query the endpoint again until two healthy URLs appear; record the recovery time.

7. Restore the normal number of instances when finished:

   ```powershell
   docker compose up -d --scale game-logic-component=1 --scale service-discovery-monitor=1
   ```

## Evidence to Record

- Date, Docker Compose version, and initial replica count.
- Instance endpoint response before the failure, during the failure, and after recovery.
- Compose status identifying the stopped instance and its health check.
- Time from stopping the instance until it disappears from the registry, and time until it re-registers after restart.
- Unit test results and the result of an authenticated gateway operation that uses Game Logic.

The unit test does not replace the integration test: the former validates selection and filtering in isolation; the latter demonstrates that Docker DNS, health checks, networks, and gateways work together in the running stack.