# Architecture

This document describes the architecture visible in the `lina-work` branch snapshot and its root `compose.yaml`. It is a description of the current implementation, not a claim that the P4 patterns have already been implemented.

## System overview

InsightfulGames is a chess platform with separate web and Android clients. Both clients enter through dedicated edge paths and API gateways. The gateways coordinate backend operations; domain services and workers communicate over internal Docker networks and RabbitMQ.

The web client supports authentication, profile and statistics, game history, single-player games, Botcito games, multiplayer matches, and tutor analysis. The Android client supports authentication, profile and statistics, game history, game details, local two-player games on one device, and account deletion. The current mobile gateway does not implement bot or online-multiplayer gameplay.

## Component and connector view

```mermaid
flowchart LR
    Browser[Web browser] --> WAFW[WAF Web]
    Android[Android app] --> WAFM[WAF Mobile]
    WAFW --> RPW[Reverse Proxy Web]
    WAFM --> RPM[Reverse Proxy Mobile]
    RPW --> FE[Frontend: Express + Vike]
    RPW --> GW[Web API Gateway]
    RPM --> MGW[Mobile API Gateway]
    GW --> AUTH[Auth]
    GW --> GL[Game Logic]
    GW --> SP[Single Player]
    GW --> MP[Multiplayer]
    GW --> TUTOR[Tutor]
    GW --> BOT[Botcito]
    GW --> PROF[Profile / Stats]
    MGW --> AUTH
    MGW --> GL
    MGW --> PROF
    MGW -. account deletion .-> TUTOR
    MGW -. local-game publish .-> SP
    AUTH <--> MQ[(RabbitMQ)]
    GL <--> MQ
    SP <--> MQ
    PROF <--> MQ
    TUTOR <--> MQ
    GL --> MONGO[(MongoDB: games)]
    AUTH --> MYSQL[(MySQL)]
    PROF --> PG[(PostgreSQL)]
    TUTOR --> MONGOA[(MongoDB: analysis)]
    AW[Analysis Worker] <--> MQ
    TW[Timeout Worker] --> GL
```

### Edge and presentation

| Component | Responsibility | Compose service / container name |
|---|---|---|
| Web WAF | Terminates client TLS, applies ModSecurity and OWASP CRS, and forwards over verified TLS | `waf-web` |
| Mobile WAF | Separate WAF entry point for Android | `waf-mobile` |
| Web reverse proxy | Routes web pages to the frontend and `/api/*` / WebSocket traffic to the web gateway | `reverse-proxy-web` |
| Mobile reverse proxy | Routes the Android API to the mobile gateway | `reverse-proxy-mobile` |
| Frontend | React + Vike application served by Express, including server-side rendering | Compose service `frontend`, container `frontend-component` |
| Web API Gateway | Public REST and WebSocket API for the browser; authenticates sessions and orchestrates user flows | `api-gateway-component` |
| Mobile API Gateway | Backend-for-frontend for Android; uses Bearer JWT authentication and directly calls backend services | `api-gateway-mobile` |

### Backend services and workers

| Component | Responsibility visible in the implementation |
|---|---|
| Auth | Registration, login, JWT/session issuance, account data, and `user.registered` outbox event |
| Game Logic | Authoritative game state, chess rules, persistence, match operations, and `game.finished` event |
| Single Player | WebSocket hub for local and bot games |
| Multiplayer | Go WebSocket hub for multiplayer matches; it uses Game Logic as the source of truth for game state |
| Tutor | Analysis and tutor operations; also participates in account deletion orchestration |
| Botcito | Stockfish-backed engine endpoint; Compose also defines a separate analysis endpoint in the same component image |
| Profile / Stats | Profile and statistics data, including consumers for user registration and completed-game events |
| Timeout Worker | Background handling of expired game deadlines through Game Logic |
| Analysis Worker | Background analysis processing using the analysis service, database, and RabbitMQ |

### Data and messaging

| Component | Purpose |
|---|---|
| MySQL (`mysql`) | Auth persistence |
| MongoDB (`mongo`) | Game Logic persistence |
| PostgreSQL (`postgres-profile`) | Profile and statistics persistence |
| MongoDB (`mongo-analysis`) | Tutor/analysis persistence |
| RabbitMQ (`rabbitmq`) | Asynchronous events and worker communication |

The repository implements event flows including `user.registered` and `game.finished`. Auth records registration events in an outbox before publication. Game Logic also records completion events with the game state so they can be retried if broker publication is not confirmed. Profile/Stats consumes registration and game-completion events; other consumers use the game-finished event for single-player updates and analysis-related processing.

## Main request paths

### Web

1. The browser connects to `waf-web` over HTTPS; WebSocket connections use WSS.
2. `waf-web` inspects requests and opens a new HTTPS connection to `reverse-proxy-web`, verifying the internal certificate and service name.
3. The reverse proxy sends page and static requests to the frontend.
4. `/api/*` requests go to the web gateway, with the `/api` prefix removed. `/api/ws/*` is upgraded and forwarded as WebSocket traffic.
5. The web gateway validates the session/JWT and coordinates calls to the backend services. It does not expose a general `/internal/*` public route.

### Android

1. The app connects to `waf-mobile` over HTTPS.
2. `waf-mobile` inspects the request and opens a new verified HTTPS connection to `reverse-proxy-mobile`.
3. The reverse proxy forwards requests to the mobile gateway.
4. The mobile gateway validates the Bearer JWT and calls Auth, Game Logic, and Profile/Stats directly. It calls Tutor only as part of account deletion and publishes local-game updates to the Single Player hub on a best-effort basis.
5. The mobile gateway does not call the web gateway.

## Deployment view

```mermaid
flowchart LR
    Browser["Web browser"] -- "HTTPS / WSS :8443<br/>HTTP :80 → 301" --> WAFW
    Android["Android app<br/>(emulator: 10.0.2.2)"] -- "HTTPS :8444" --> WAFM
    subgraph HOST["Docker host: one machine, docker compose (project insightfulgames)"]
        subgraph PUB["public_network 10.20.1.0/24"]
            WAFW["waf-web<br/>10.20.1.13"]
            WAFM["waf-mobile<br/>10.20.1.14"]
        end
        RPW["reverse-proxy-web<br/>10.20.1.11 · 10.20.2.10"]
        RPM["reverse-proxy-mobile<br/>10.20.1.12 · 10.20.2.11"]
        subgraph API["private_api 10.20.2.0/24 (internal)"]
            FE["frontend<br/>10.20.2.12"]
        end
        GW["api-gateway-component<br/>10.20.2.14 · 10.20.3.11"]
        MGW["api-gateway-mobile<br/>10.20.2.13 · 10.20.3.10"]
        subgraph BACK["private_back 10.20.3.0/24 (internal)"]
            SVC["auth · game-logic · single-player · multiplayer<br/>tutor · botcito · botcito-analysis · profile-stats<br/>10.20.3.12 – .19"]
            WK["timeout-worker · analysis-worker<br/>10.20.3.20 – .21"]
            MQ[("rabbitmq<br/>10.20.3.22")]
            DB[("mongo · mongo-analysis · mysql · postgres-profile<br/>10.20.3.23 – .26<br/>named volumes")]
        end
    end
    WAFW -- "HTTPS, internal CA verified" --> RPW
    WAFM -- "HTTPS, internal CA verified" --> RPM
    RPW --> FE
    RPW --> GW
    RPM --> MGW
    GW --> SVC
    MGW --> SVC
    SVC --> DB
    SVC <--> MQ
    WK <--> MQ
    WK --> SVC
```

Each box is a container. A container drawn between two subnets has one IP in each: the reverse proxies bridge `public_network` and `private_api`, and the gateways bridge `private_api` and `private_back`. Certificates are bind-mounted read-only from `certs/`; databases and the broker keep their data in named volumes. `iniciar.cmd` / `bash iniciar.sh` prepare `.env` and the certificates and start this deployment (`docs/deployment.md`).

The Compose file defines three IPv4 bridge networks:

| Network | Subnet | `internal` | Main members |
|---|---|---|---|
| `public_network` | `10.20.1.0/24` | No | Two WAFs and two reverse proxies |
| `private_api` | `10.20.2.0/24` | Yes | Reverse proxies, frontend, and both API gateways |
| `private_back` | `10.20.3.0/24` | Yes | Both API gateways, backend services, workers, databases, and RabbitMQ |

The reverse proxies bridge `public_network` and `private_api`. The two API gateways bridge `private_api` and `private_back`. No container is attached to both `public_network` and `private_back`.

Only the WAFs publish host ports:

| WAF | Host mapping | Purpose |
|---|---|---|
| `waf-web` | `${FRONTEND_PORT}:8080` | Web HTTP entry; redirects to HTTPS |
| `waf-web` | `${FRONTEND_HTTPS_PORT}:8443` | Web HTTPS and WSS entry |
| `waf-mobile` | `${MOBILE_HTTPS_PORT}:8443` | Android HTTPS entry |

The reverse proxies expose container ports only. Their TLS listeners use port `8443`; their HTTP listeners exist for health checking and the documented internal redirect/HTTPS-required behavior. Backend services and databases are not published to the host in this Compose configuration.

## Layered view

```mermaid
flowchart TB
    subgraph L1["1 · Client"]
        C1["Web browser"]
        C2["Android app"]
    end
    subgraph L2["2 · Edge / security"]
        E1["waf-web · waf-mobile<br/>TLS termination, ModSecurity + CRS"]
        E2["reverse-proxy-web · reverse-proxy-mobile<br/>routing, rate limit, header cleaning"]
    end
    subgraph L3["3 · Presentation and API"]
        P1["Frontend (Express + Vike SSR)"]
        P2["Web API Gateway · Mobile API Gateway<br/>shared orchestration package"]
    end
    subgraph L4["4 · Application / domain"]
        D1["Auth · Game Logic · Single Player · Multiplayer<br/>Tutor · Botcito · Profile/Stats"]
    end
    subgraph L5["5 · Background processing"]
        B1["Timeout Worker · Analysis Worker"]
    end
    subgraph L6["6 · Data and messaging"]
        M1[("MySQL · MongoDB ×2 · PostgreSQL · RabbitMQ")]
    end
    L1 --> L2 --> L3 --> L4 --> L6
    L5 --> L4
    L5 --> L6
```

An arrow means "is allowed to use". Each layer calls only the layer below it; no client reaches the API layer without passing through the edge, and the edge never reaches the domain or data layers directly. The workers are triggered by time or by events and use the domain services and the data/messaging layer.

The logical layers are:

1. **Client layer:** browser and Android app.
2. **Edge/security layer:** WAF and reverse proxy; client TLS termination occurs at the WAF, followed by a separate verified TLS connection to the reverse proxy.
3. **Presentation and API layer:** React/Vike frontend and the web/mobile API gateways.
4. **Application/domain layer:** Auth, Game Logic, Single Player, Multiplayer, Tutor, Botcito, and Profile/Stats.
5. **Background processing layer:** Timeout Worker and Analysis Worker.
6. **Data and messaging layer:** MySQL, MongoDB, PostgreSQL, and RabbitMQ.

This is a logical view. The Docker networks and containers are described separately in the deployment view.

## Decomposition view

```mermaid
flowchart TB
    IG["InsightfulGames"]
    IG --> CL["Clients"]
    IG --> EDGE["Edge"]
    IG --> GWS["Gateways"]
    IG --> DOM["Domain services"]
    IG --> BG["Workers"]
    IG --> OPS["Data and operations"]
    CL --> FE["frontend/<br/>pages · components · session · game UI"]
    CL --> MOB["mobile/<br/>Android app · network client"]
    EDGE --> WAF["backend/waf/"]
    EDGE --> RP["backend/reverse-proxy/<br/>nginx · secure-channel · escenarios"]
    GWS --> GWW["backend/api-gateway/"]
    GWS --> GWM["backend/api-gateway-mobile/"]
    GWS --> ORQ["backend/gateway-shared/orchestration/"]
    DOM --> AUTH["backend/auth-component/"]
    DOM --> GL["backend/GameLogic/"]
    DOM --> SP["backend/GameService/<br/>(Single Player)"]
    DOM --> MP["backend/multiplayer-component/"]
    DOM --> TUT["backend/tutor-component/"]
    DOM --> BOT["backend/botcito-component/"]
    DOM --> PROF["backend/profile-stats-component/"]
    BG --> AW["backend/analysis-worker/"]
    BG --> TW["backend/timeout-worker/"]
    OPS --> DBI["database/<br/>init scripts"]
    OPS --> NS["backend/network-segmentation/"]
    OPS --> PERF["performance/<br/>k6"]
    OPS --> INI["iniciar.* · scripts/<br/>environment setup"]
```

| Repository path | Decomposition |
|---|---|
| `frontend/` | Pages, shared components, session handling, game UI, history, profile, statistics, multiplayer, and tutor UI |
| `mobile/` | Android application and network client |
| `backend/api-gateway/` | Web API routes, JWT/session handling, REST/WebSocket flows, and request orchestration |
| `backend/api-gateway-mobile/` | Mobile API routes, Bearer JWT handling, mobile account/game flows |
| `backend/gateway-shared/orchestration/` | Shared account, analysis, game, multiplayer, visibility, upstream, and WebSocket orchestration modules |
| `backend/GameLogic/` | Game domain, rules, persistence, REST API, and game events |
| `backend/GameService/` | Single-player WebSocket service |
| `backend/multiplayer-component/` | Go multiplayer service, domain, HTTP API, Game Logic client, messaging, and realtime hub |
| `backend/auth-component/` | Authentication domain, persistence, JWT, and registration outbox |
| `backend/profile-stats-component/` | Profile/statistics domain, persistence, and event consumers |
| `backend/tutor-component/` and `backend/botcito-component/` | Tutor and engine/analysis capabilities |
| `backend/analysis-worker/` and `backend/timeout-worker/` | Asynchronous and time-based processing |
| `backend/reverse-proxy/` and `backend/waf/` | Nginx edge routing and WAF support configuration |
| `database/` | MySQL, PostgreSQL, and MongoDB initialization scripts |
| `performance/` | k6 scenarios, monitoring, and committed result summaries |
| `iniciar.cmd`, `iniciar.ps1`, `iniciar.sh`, `scripts/` | One-command setup: development certificates, `.env` completion and `docker compose up` |

## Architectural patterns visible in this branch

- **API Gateway / Backend for Frontend:** separate gateways for web and mobile.
- **Orchestration:** both gateways use the shared orchestration package for common flows; the mobile gateway retains client-specific API behavior.
- **Reverse Proxy:** separate Nginx instances route web and mobile traffic.
- **Web Application Firewall:** separate ModSecurity/OWASP CRS entry points for the two clients.
- **Secure Channel:** TLS from client to WAF and a second, certificate-verified TLS connection from WAF to reverse proxy.
- **Network Segmentation:** three Docker networks with explicit membership and internal networks for the API/backend zones.
- **Event-Driven Communication:** RabbitMQ topics, queues, retry/dead-letter paths, and outbox-based publication for important events.
- **Database per Service:** Auth, Game Logic, Profile/Stats, and analysis use separate data stores/instances in the Compose topology.

## Current limitations relevant to P4

- The Compose file defines one instance per application service and does not define a load balancer or service replica configuration.
- The databases are single Compose services in this snapshot; no database replication topology is configured.
- Docker Compose service-name DNS and Nginx runtime DNS resolution are used for service addressing. There is no separate service registry or health-aware discovery subsystem in this snapshot.
- No multi-node cluster deployment is defined in the root Compose file.
- These observations describe the submitted branch only. The separate branch that is testing certificate provisioning or WAF changes within Compose is not included in this description.
