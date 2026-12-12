# Service Discovery in InsightfulGames

## Purpose and scope

This implementation covers discovery of **Game Logic** instances by the web and mobile gateways within the private `private_back` network. The C&C view keeps the API Gateways as clients and Game Logic as the domain service; the monitor is not placed at the public entry point and does not replace the reverse proxies.

Instance registration relies on Docker Compose's internal DNS. Compose associates the name `game-logic-component` with the addresses of the replicas attached to the network. The `service-discovery-monitor` component resolves that name, probes each address individually using `GET /health`, and publishes healthy instances through its internal API. The web and mobile gateways query that list and select an instance when making a Game Logic call.

```mermaid
flowchart LR
    DNS[Docker Compose DNS] -->|game-logic-component IPs| Monitor[Service Discovery Monitor]
    Monitor -->|GET /health per IP| Logic[Game Logic instances]
    Web[Web API Gateway] -->|healthy instance list| Monitor
    Mobile[Mobile API Gateway] -->|healthy instance list| Monitor
    Web -->|selects an instance| Logic
    Mobile -->|selects an instance| Logic
```

## Components

| Component | Responsibility |
|---|---|
| Docker Compose DNS | Registers containers attached to `private_back` by service name and resolves the name to the current instances. |
| `service-discovery-monitor` | Probes DNS-resolved IPs every 2 seconds and keeps in memory those that return `200` with `{"status":"ok"}` from `/health`. |
| Web and mobile API Gateways | Query `GET /v1/services/game-logic/instances`, cache the list for two seconds, randomly select a healthy endpoint, and send the operation to it. |
| Game Logic | Exposes the existing health endpoint and handles `/internal/logic/*` operations. Its replicas share the MongoDB persistence configured for the service. |

## Tactics and patterns

- **DNS-based Service Discovery:** Compose networking manages address registration and removal as containers connect, stop, or are recreated. No Game Logic instance IP is configured manually.
- **Active health monitoring:** the monitor checks each address individually. Any response other than `200`, a payload other than `{"status":"ok"}`, a connection error, or a timeout excludes that address from the published list.
- **Ephemeral Service Registry:** the monitor keeps the list in memory and rebuilds it by querying DNS and running health checks. It is not persisted or managed manually.
- **Client-side discovery and basic load balancing:** the shared gateway HTTP connector queries the registry and selects one of the healthy instances. Calls to other services retain the existing direct mechanism.
- **Fail closed:** if the registry does not respond or no healthy instances are available, the Game Logic call returns `503 SERVICES_UNAVAILABLE`; traffic is not deliberately sent to an unconfirmed instance.
- **Network segmentation:** the monitor and Game Logic are on `private_back`; the gateways use that network for internal calls. The monitor does not publish ports to the host.
- **Caching:** each gateway process caches the published list for two seconds through `DISCOVERY_CACHE_SECONDS`, reducing discovery traffic while allowing periodic updates.
- **Failure isolation:** transport failures, discovery timeouts, invalid responses and empty registries are converted to `503 SERVICES_UNAVAILABLE`.

## Configuration

Intervals are configured in Compose through `DISCOVERY_POLL_INTERVAL` (2 s) and `DISCOVERY_PROBE_TIMEOUT` (1.5 s). The monitor listens on internal port `8092`, separate from the Timeout Worker, and exposes only `8092` through Compose. The gateways receive `SERVICE_DISCOVERY_URL=http://service-discovery-monitor:8092`.

Game Logic must not declare `container_name` or a fixed IP on `private_back`, allowing Compose to create more than one container for the service. All instances retain the same service DNS name. The fixed Game Logic IP `10.20.3.13` has been removed from the Compose configuration so that replicas can receive addresses assigned by Docker.

## Implementation in the gateways

The web and mobile gateways use the shared HTTP implementation in `gateway-shared/orchestration/upstream.py`. When `service == "logic"`, the connector first queries `SERVICE_DISCOVERY_URL/v1/services/game-logic/instances` and only then calls `/internal/logic{path}` on a selected instance.

The direct `GAME_LOGIC_URL` remains as the fallback only for deployments that do not configure `SERVICE_DISCOVERY_URL`. In the integrated Compose deployment discovery is configured and the fixed service name is not used as the target for Game Logic operations.

The discovery cache is process-local and is rebuilt independently by each gateway replica. This avoids a shared state dependency while a registry is being used, and it does not delay the monitor's two-second health refresh by more than the configured cache interval.

## Validation

The monitor tests verify that:

- unhealthy and malformed `/health` responses are excluded;
- DNS with no instances returns an empty list;
- added instances appear and removed instances disappear.

The gateway tests verify that:

- a Game Logic call is directed to an instance returned by the monitor;
- an empty discovery registry produces `503 SERVICES_UNAVAILABLE`.

Run the unit tests from the repository root:

```powershell
python -m pytest "backend/service discovery/test_monitor.py" backend/api-gateway/tests/test_upstream.py -q
```

The unit verification currently covers the monitor and the shared HTTP connector. Docker Compose integration is additionally specified in [scenario-and-tests.md](scenario-and-tests.md) and in [docs/escenario-service-discovery.md](../../docs/escenario-service-discovery.md).

## Limitations and availability

The scope is Docker Compose on a single host, not a distributed registry or a multi-node deployment. The monitor is stateless and can be scaled as a Compose service; its replicas rebuild the list independently. For production, the availability of the monitor and Docker DNS must also be verified, and an orchestrator or distributed registry should be considered if multi-node discovery is required.

The scenario's detection target is to remove a failed instance from the list within 5 seconds. This is a test target, not a stated guarantee; it must be measured using the procedure in [scenario-and-tests.md](scenario-and-tests.md). Periodic updates may allow one final call to an address that has just failed. Game operations are not automatically retried because an operation that times out may already have been applied.