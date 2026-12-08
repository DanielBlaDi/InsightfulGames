# Security

This document summarizes the security controls visible in the current branch. It does not claim that the whole internal network is encrypted or that P4 reliability patterns have been implemented.

## Security boundaries

The public entry is split between the web client and Android client:

```text
Browser -- HTTPS/WSS --> waf-web -- verified HTTPS --> reverse-proxy-web --> frontend / web gateway
Android -- HTTPS -----> waf-mobile -- verified HTTPS --> reverse-proxy-mobile --> mobile gateway
```

The WAFs are attached only to `public_network`. The reverse proxies bridge `public_network` and `private_api`. The API gateways bridge `private_api` and `private_back`. No container is attached to both `public_network` and `private_back`.

## WAF

The Compose file defines two independent `owasp/modsecurity-crs:nginx` services:

- `waf-web` protects web pages, REST API requests, and WebSocket upgrades.
- `waf-mobile` protects the Android API.

Both use ModSecurity with the OWASP Core Rule Set in blocking mode and write relevant audit entries to stdout. The allowed-method lists differ by client:

- Web: `GET HEAD POST OPTIONS PATCH DELETE`.
- Mobile: `GET HEAD POST OPTIONS DELETE`.

Only the WAFs publish host ports. HTTP on the web entry is intended for redirect to HTTPS; the mobile entry does not publish HTTP.

## TLS

There are two separate TLS connections:

1. **Client → WAF:** public development certificate for localhost/device testing or a public CA certificate in deployment.
2. **WAF → reverse proxy:** a certificate signed by a separate internal CA. The WAF verifies both the certificate chain and the proxy service name.

The configured protocol versions are TLS 1.2 and TLS 1.3. TLS 1.0 and TLS 1.1 are disabled in the Nginx TLS configuration. The configured TLS 1.2 cipher list uses ECDHE with AES-GCM or ChaCha20-Poly1305; session tickets are disabled.

Certificates and keys are mounted read-only. The public WAF certificate directory is supplied through `EDGE_TLS_DIR`; the internal CA certificate is supplied through `INTERNAL_CA_CERT`; the two proxy certificate directories are supplied through `INTERNAL_WEB_TLS_DIR` and `INTERNAL_MOBILE_TLS_DIR`.

**Important scope limit:** TLS terminates at the reverse proxies. Requests from the reverse proxies to the frontend and gateways, and service-to-service communication within the internal Docker networks, use the protocols configured by those components (primarily HTTP and AMQP here). This is not end-to-end TLS or mutual TLS between every microservice.

Certificate files are generated on the host before startup, by `iniciar.cmd` / `bash iniciar.sh` or by hand (`docs/deployment.md`). Compose does not create them: the mounts use `create_host_path: false`, so a missing certificate stops startup with a visible error instead of falling back to HTTP.

## Reverse-proxy controls

The Nginx configuration applies the following controls:

- Separate web and mobile reverse proxies.
- `/api/internal/*` on the web entry and `/internal/*` on the mobile entry are rejected at the edge.
- Client-supplied `X-User-Id` is cleared before proxying.
- Authentication login/register endpoints are limited to 10 requests per second per source IP with a burst of 20; excess requests receive HTTP 429.
- The web proxy supports WebSocket upgrade for WSS.
- HSTS is configurable through `HSTS_MAX_AGE`.
- Nginx version disclosure is disabled.

The gateway independently validates JWT/session identity. The web gateway accepts its session cookie and Bearer token path; the mobile gateway uses Bearer JWT authentication. The trusted user ID is derived from the validated token's `sub` claim, not from a client-provided identity header.

## Network segmentation

| Network | Subnet | Purpose |
|---|---|---|
| `public_network` | `10.20.1.0/24` | WAFs and reverse proxies |
| `private_api` | `10.20.2.0/24` | Reverse proxies, frontend, and gateways |
| `private_back` | `10.20.3.0/24` | Gateways, backend services, workers, databases, and broker |

`private_api` and `private_back` are configured as internal Docker networks. The reverse proxies do not have direct access to Auth, Game Logic, databases, or RabbitMQ; backend service access is through the API gateways.

## Security scenarios

Each scenario follows the quality-attribute scenario template: source, stimulus, artifact, environment, response and response measure. The environment of all five is the same: the full stack running with `docker compose` on one host in normal operation, measured through the public entries (`waf-web` :8443, `waf-mobile` :8444). The measures are the ones recorded by the scripts named in each row. Scenarios 1–3 are the patterns required by the assignment; scenarios 4 and 5 are the team's own.

### 1. Secure Channel (TLS)

| Part | Description |
|---|---|
| Source | Attacker on the network path between the client and the system, or a component impersonating a reverse proxy inside the Docker network |
| Stimulus | Tries to read or alter traffic: plain HTTP, TLS 1.0/1.1 downgrade, a certificate from an untrusted CA, a certificate with the wrong name |
| Artifact | Client → WAF connection (public certificate) and WAF → reverse proxy connection (internal CA) |
| Response | HTTP is redirected (301) before any proxying. TLS 1.0/1.1 and untrusted or wrong-name certificates are rejected. The WAF verifies chain and name of the proxy certificate and answers 502 if it fails. The session cookie is `Secure; HttpOnly; SameSite=Lax` |
| Response measure | 84/84 runtime checks and 87/87 with the negative upstream control (`verificar_canal_seguro.py`); 85/85 static checks (`validar_config.py`); 0 connections accepted with TLS < 1.2 or an invalid certificate |
| Tactics | Resist attacks: encrypt data, authenticate actors (server certificates), limit exposure |
| Pattern | Secure Channel |

### 2. Reverse Proxy

| Part | Description |
|---|---|
| Source | Authenticated or anonymous external user |
| Stimulus | Requests internal routes (`/internal` written in upper case, percent-encoded, with `..`, `//` or `;`); connects straight to service ports; sends `X-User-Id` with another user's id |
| Artifact | `reverse-proxy-web` and `reverse-proxy-mobile`, and the services behind them |
| Response | The proxy rejects internal routes before any gateway sees them, only the WAFs publish ports, and the client's `X-User-Id` is removed; identity comes from the validated token |
| Response measure | Internal routes: 39/39 web and 34/34 mobile blocked (100 %), 0 in gateway logs. Ports: 0/15 reachable from the host. Impersonation: 0/56 responses with the victim's data; 28/28 requests without a token → 401 (`medir_resistencia.py`, `docs/escenarios-seguridad-reverse-proxy.pdf`) |
| Tactics | Resist attacks: limit exposure, limit access, separate entities |
| Pattern | Reverse Proxy |

### 3. Network Segmentation

| Part | Description |
|---|---|
| Source | Attacker who has taken over an edge container (WAF or reverse proxy) |
| Stimulus | Tries to open TCP connections from that container to services, databases or the broker in other subnets |
| Artifact | Docker networks `public_network`, `private_api` and `private_back` (the last two `internal`) |
| Response | Only the allowed paths exist: WAF → proxy, proxy → frontend/gateway, gateway → services. No container is attached to both `public_network` and `private_back` |
| Response measure | 45 connection attempts: 15/15 allowed paths reached, 30/30 forbidden paths blocked, 0 violations; network audit 40/40 (`backend/network-segmentation/probar_subredes.py`, `resultados-subredes.json`) |
| Tactics | Resist attacks: separate entities, limit access, limit exposure |
| Pattern | Network Segmentation |

### 4. Web Application Firewall (team pattern)

| Part | Description |
|---|---|
| Source | External attacker, manual or with automated scanners (sqlmap, Nikto) |
| Stimulus | Sends malicious requests to the public entries: SQL injection (query, JSON body, UNION, time-based), XSS (query, JSON, `javascript:`), path traversal and LFI, command and PHP injection, Log4Shell, probes for `.env` or `.git`, SSRF, NoSQL injection, methods and Content-Types that are not allowed |
| Artifact | `waf-web` and `waf-mobile` (ModSecurity + OWASP Core Rule Set, blocking mode, paranoia level 1) and everything behind them |
| Response | The WAF decrypts and inspects each request and blocks it at the edge, before it reaches a reverse proxy, writing the reason to its audit log. Legitimate traffic, including passwords that contain `'`, `--`, `<>` or `1=1`, passes unchanged |
| Response measure | 49/49 malicious requests (100 %) stopped at the WAF: 44 by CRS (403), 5 by the WAF's Nginx (400/405). 0 of them appear in reverse-proxy or gateway logs. 32/32 legitimate requests succeed (0 false positives) |
| Tactics | Detect attacks: detect intrusion (signatures and anomaly score); Resist attacks: validate input, limit access |
| Pattern | Web Application Firewall (Intercepting Validator) |

### 5. Rate Limiting of authentication (team pattern)

| Part | Description |
|---|---|
| Source | External attacker running a password-guessing script from one IP |
| Stimulus | 300 login attempts with wrong passwords, as fast as possible (50 concurrent; 44 attempts/s on web, 57 attempts/s on mobile) while a legitimate user logs in from another IP |
| Artifact | Login and register endpoints, through `reverse-proxy-web` and `reverse-proxy-mobile` (`limit_req`, 10 requests/s per IP, burst 20) |
| Response | Nginx lets through at most the configured rate per IP and answers 429 to the rest without calling Auth. Other IPs keep their own quota |
| Response measure | Rate reaching Auth: 8.7 attempts/s web and 9.3 attempts/s mobile, under the 10/s limit; the attack is slowed 5–6×. Blocked with 429: 220/300 web and 230/300 mobile; 80 and 70 attempts reached Auth, within the theoretical maximum of 89 and 73 for that duration. Legitimate user: 20/20 logins OK on each entry (p95 805 ms web, 340 ms mobile) (`medir_resistencia.py`, S1) |
| Tactics | Resist attacks: limit access; Detect attacks: detect service denial |
| Pattern | Rate Limiting (Throttling) |

The percentage blocked depends on how long the attack lasts: the first burst of 20 requests always passes. That is why the measure is the rate that reaches Auth, not the share of 429 responses. On Docker Desktop, every client on the host reaches the proxy with the same IP (the Docker gateway), so the legitimate user in scenario 5 is simulated from a container on the internal network.

## Evidence already present in the repository

The following results are recorded in the TLS/WAF documentation and evidence files for the November 24, 2026 test run. They are repository-reported results, not tests rerun as part of this documentation refresh.

| Check | Recorded result |
|---|---:|
| Static TLS/WAF configuration validation | 85/85 |
| Runtime secure-channel checks | 84/84 |
| Negative upstream-certificate control | 87/87 |
| WAF attack battery | 49/49 malicious requests blocked |
| Legitimate traffic battery | 32/32 requests completed without false positives |

The reported security checks include protocol-version enforcement, rejection of untrusted or wrong-name certificates, HSTS, secure session-cookie attributes, WSS, internal-route blocking, allowed HTTP methods, upstream certificate verification, and SQL injection/XSS test cases.

Additional reverse-proxy scenario measurements are preserved in `docs/escenarios-seguridad-reverse-proxy.pdf`. The TLS evidence is preserved in `docs/evidencias/evidencias-canal-seguro-waf.pdf` and `docs/evidencias/resultados-canal-seguro.json`.

## P4 security carry-forward

P4 requires the P3 security scenarios to remain ensured during the reliability redesign. The current scenarios to carry forward are:

- Reverse Proxy.
- Network Segmentation.
- Rate Limiting.
- Secure Channel (TLS) with WAF.

For each new P4 pattern, check that the redesign does not bypass the WAF, expose internal ports, reintroduce client-trusted identity headers, weaken TLS verification, or bypass the rate limits.

## Key-handling rules

- Keep `.env` out of Git.
- Keep `certs/` out of Git.
- Never share `rootCA-key.pem`, `certs/internal/ca/ca.key`, `tls.key`, database passwords, JWT secrets, or test-user tokens.
- If private keys or credentials are included in a shared archive, treat them as exposed and rotate/reissue them.
