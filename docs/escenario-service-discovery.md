# Service Discovery Pattern

The Service Discovery Pattern allows InsightfulGames to locate healthy replicas of the Game Logic
component without configuring their individual IP addresses in every gateway.

Docker Compose registers the containers of `game-logic-component` in the internal DNS of
`private_back`. A service-discovery monitor resolves the name of the service every two seconds,
probes every returned IP through `GET /health` and keeps only replicas that respond with HTTP 200
and `{"status":"ok"}`. The monitor publishes this health-aware registry at:

```text
GET /v1/services/game-logic/instances
```

The web and mobile API gateways cache the published list for two seconds, select a published
instance for Game Logic operations and return `503 SERVICES_UNAVAILABLE` when the registry is
unavailable or contains no healthy instances. No fixed Game Logic replica IP is used when
discovery is configured.

## Tactics and patterns

- **DNS-Based Service Discovery:** Docker Compose DNS discovers and removes Game Logic replicas
  as containers are created or stopped.
- **Active health monitoring:** the monitor periodically executes probes and rejects unhealthy or
  malformed responses.
- **Ephemeral service registry:** the healthy-instance list is reconstructed in memory and is not
  persisted manually.
- **Client-side discovery:** each API gateway obtains the registry and selects one instance.
- **Basic load balancing:** published instances are selected randomly, distributing calls among
  healthy replicas.
- **Remove from service:** an instance that fails a health check is excluded from subsequent
  registry results.
- **Fail-closed:** if no healthy instance remains, the gateway does not call the fixed DNS name
  and reports `503 SERVICES_UNAVAILABLE`.
- **Timeout:** health probes and discovery queries have bounded execution times.
- **Network segmentation:** discovery and Game Logic operate only in `private_back`; the monitor
  does not publish an application port to the host.

This strategy is appropriate for the current single-host Docker Compose deployment. A
distributed registry would add coordination and availability requirements that are not justified
for the present node topology.

## Scenario 1: Discovery and scale-out

**Source:** An operator adds a second replica of Game Logic by scaling the Compose service.

**Stimulus:** A second healthy container for `game-logic-component` is started while the system
is handling normal traffic.

**Artifact:** Docker Compose DNS, the service-discovery monitor and the web/mobile API gateways.

**Environment:** Integrated Docker deployment with Game Logic, both API gateways and the monitor
connected to `private_back`.

**Response:** Docker Compose registers the new container in the internal DNS. The monitor resolves
both addresses, probes each one through `/health`, and publishes both endpoints after they pass
the health check. A gateway obtains the registry and selects one healthy endpoint for each
operation.

**Response measure:** The second instance appears in the registry within five seconds of becoming
healthy. Calls made after scale-out can be served by either instance, while the original instance
continues serving traffic.

| Measure | Objective | Test |
|---|---:|---|
| Instances detected | Both replicas published | Query the discovery endpoint |
| Detection time | <= 5 seconds | Record the time from container health to registry visibility |
| Healthy-instance selection | A call reaches only a published instance | Correlate gateway and Game Logic logs |
| Continued availability | No service interruption during scale-out | Execute read/write checks during scaling |

## Scenario 2: Instance failure and recovery

**Source:** A Game Logic replica stops responding correctly or the container is stopped.

**Stimulus:** One of two Game Logic replicas becomes unhealthy or unavailable.

**Artifact:** Service-discovery monitor, the remaining Game Logic replica and the API gateways.

**Environment:** Game Logic is operating with two replicas in the integrated Docker deployment.

**Response:** The next monitor cycle resolves DNS and probes both replicas. The failed address is
excluded after a failed health check, timeout or malformed response. The remaining replica is
published and continues receiving traffic. If no healthy replica remains, Game Logic calls receive
`503 SERVICES_UNAVAILABLE`. After the failed container is restarted and passes `/health`, it is
added again in a later monitor cycle.

**Response measure:** The failed instance is removed within five seconds. The remaining instance
continues serving traffic, and the restarted instance reappears after passing `/health`.

| Measure | Objective | Test |
|---|---:|---|
| Failure detection | Failed instance absent within <= 5 seconds | Poll the registry after stopping it |
| Failover | Remaining replica continues serving | Execute Game Logic requests during failure |
| Empty registry | HTTP 503, `SERVICES_UNAVAILABLE` | Stop all replicas and call Game Logic |
| Recovery | Restarted instance appears after `/health` succeeds | Restart and poll the registry |

Operations that can be re-applied or mutate game state are not automatically retried after a
network timeout, because the original request may already have been processed. The monitor refresh
interval is two seconds, so at most one stale registry selection may reach an instance that fails
during the interval between cycles.
