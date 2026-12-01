# Deployment

This guide describes the `lina-work` branch snapshot. The root `compose.yaml` includes `waf-web` and `waf-mobile`, but certificate material is generated on the host and mounted into the containers. This branch does not generate certificates automatically as part of `docker compose up`.

The commands below follow the documented Windows + Docker Desktop + PowerShell development setup. Linux and macOS users may need to adapt package installation and file permissions.

## Prerequisites

- Docker Desktop or Docker Engine with Compose v2.
- Python 3 and `pip`.
- `mkcert` for a trusted local development certificate.
- Android Studio and an emulator for the mobile client.

## Environment setup

Create `.env` from `.env.example` and fill in every required value. Do not overwrite an existing `.env` without preserving its local values.

Important groups of variables:

- Public entry ports: `FRONTEND_PORT`, `FRONTEND_HTTPS_PORT`, `MOBILE_HTTPS_PORT`.
- TLS/HSTS: `HSTS_MAX_AGE`, `EDGE_TLS_DIR`, `INTERNAL_CA_CERT`, `INTERNAL_WEB_TLS_DIR`, `INTERNAL_MOBILE_TLS_DIR`.
- Authentication: `JWT_SECRET`, `JWT_ALGORITHM`, `COOKIE_SECURE`, `WS_ALLOWED_ORIGINS`.
- Databases and messaging: MySQL, MongoDB, PostgreSQL, and RabbitMQ credentials/database names.
- Application behavior: tutor/engine, analysis worker, timeout worker, and multiplayer settings.

`JWT_SECRET` must be at least 32 bytes and `JWT_ALGORITHM` must be `HS256`. In the development setup with web HTTPS on port 8443, use `WS_ALLOWED_ORIGINS=https://localhost:8443` and `COOKIE_SECURE=true`. Set `HSTS_MAX_AGE=0` for localhost development; configure HSTS deliberately for a real domain.

## Development certificates

The WAF uses a public development certificate for the client-to-WAF connection. Each reverse proxy uses a separate internal certificate for the WAF-to-proxy connection. The WAF receives only the internal CA certificate; the CA private key is not mounted into any container.

From the repository root, in PowerShell:

```powershell
winget install FiloSottile.mkcert
mkcert -install
New-Item -ItemType Directory -Force certs\edge | Out-Null
mkcert -cert-file certs\edge\tls.crt -key-file certs\edge\tls.key localhost 127.0.0.1 ::1 10.0.2.2
```

Generate the internal CA and reverse-proxy certificates:

```powershell
python -m pip install cryptography
python backend\reverse-proxy\secure-channel\generar_certs_internos.py
```

The script creates `certs/internal/ca/`, `certs/internal/reverse-proxy-web/`, and `certs/internal/reverse-proxy-mobile/` if they do not already exist. It does not overwrite existing certificates by default.

Set these paths in `.env`:

```dotenv
EDGE_TLS_DIR=./certs/edge
INTERNAL_CA_CERT=./certs/internal/ca/ca.crt
INTERNAL_WEB_TLS_DIR=./certs/internal/reverse-proxy-web
INTERNAL_MOBILE_TLS_DIR=./certs/internal/reverse-proxy-mobile
```

`certs/` and private-key extensions are ignored by Git. Do not share `certs/`, `rootCA-key.pem`, `ca.key`, `tls.key`, or any other private key. The public development CA must be trusted by the host browser. Android emulator setup is described below.

For another client device, include the host's reachable IP or DNS name in the development certificate SANs and adjust `WS_ALLOWED_ORIGINS` to the exact browser origin.

## Validate and start

From the repository root:

```bash
docker compose config --quiet
```

Optional static WAF/TLS validation (requires `crossplane` and `pyyaml`):

```bash
python -m pip install crossplane pyyaml
python backend/reverse-proxy/secure-channel/validar_config.py
```

Build and start the stack:

```bash
docker compose up --build -d
```

Check service state and logs:

```bash
docker compose ps
docker compose logs --tail=100
docker compose logs -f
```

A running container is not necessarily ready to serve requests. Check health status and the service logs if something remains unhealthy or restarts.

## Access points

With the common local development values:

| Client | Address |
|---|---|
| Web browser | `https://localhost:8443` |
| Web HTTP redirect | `http://localhost:80` |
| Android emulator | `https://10.0.2.2:8444/` |

These host ports come from `.env`; use the configured values if they differ. Only the WAF containers publish ports. Reverse proxies, gateways, backend services, workers, databases, and RabbitMQ are not directly published by this Compose file.

## Android emulator

The debug build uses `https://10.0.2.2:8444/` by default. `10.0.2.2` is the host computer as seen from the Android emulator.

Export the local mkcert root CA to the emulator:

```powershell
adb push "$(mkcert -CAROOT)\rootCA.pem" /sdcard/Download/insightful-dev-ca.pem
```

On the emulator, open Settings → Security (or Security & privacy) → Encryption & credentials → Install a certificate → CA certificate, and select `insightful-dev-ca.pem`.

The debug Android network configuration trusts user-installed CAs. The release configuration trusts only system CAs and requires a URL beginning with `https://`. Do not disable certificate or hostname verification.

For a physical device, set `insightfulDebugBaseUrl` to the host machine's LAN address and create a certificate containing that address in its SAN list.

## Database initialization and persistence

The scripts under `database/` are run by the official database images only when their named data volumes are empty. Recreating containers does not re-run initialization against existing data.

`docker compose down` removes containers and networks but keeps named volumes. Avoid `docker compose down -v` unless you intentionally want to delete local database data.

## Stop and restart

Stop the stack:

```bash
docker compose down
```

Start it again without rebuilding:

```bash
docker compose up -d
```

Rebuild after source or Dockerfile changes:

```bash
docker compose up --build -d
```

## Runtime TLS/WAF verification

With the stack running and `TLS_CA_FILE` set to the mkcert `rootCA.pem`, install the compatible WebSocket client dependency and run:

```powershell
python -m pip install "websockets<14"
$env:TLS_CA_FILE = "$(mkcert -CAROOT)\rootCA.pem"
python backend\reverse-proxy\secure-channel\verificar_canal_seguro.py
```

The `--control-negativo-upstream` option intentionally recreates the web reverse proxy with invalid upstream certificate material to check that the WAF rejects it. Use that option only in a disposable development/test environment.

## Production notes

The local mkcert CA is not a production certificate authority. For a public deployment, use a certificate issued by a publicly trusted CA, configure the real hostnames in the certificate and `WS_ALLOWED_ORIGINS`, set `COOKIE_SECURE=true`, and use an appropriate non-zero HSTS policy. The Android release build must use a production HTTPS base URL with a certificate trusted by the Android system store.
