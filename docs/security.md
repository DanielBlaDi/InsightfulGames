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

The current branch requires certificate files to be generated on the host before startup. It does not provision them automatically in Compose.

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
