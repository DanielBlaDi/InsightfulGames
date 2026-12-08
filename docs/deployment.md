# Deployment

This guide describes the `lina-work` branch snapshot. The root `compose.yaml` includes `waf-web` and `waf-mobile`. Certificate material is generated on the host and mounted into the containers read-only; `docker compose up` alone does not create it. The `iniciar` scripts do.

## Quick start (recommended)

Only Docker is required: Docker Desktop on Windows and macOS, or Docker Engine with the Compose v2 plugin on Linux. From the repository root:

| System | Command |
|---|---|
| Windows | `.\iniciar.cmd` in a terminal, or double-click `iniciar.cmd` |
| macOS / Linux | `bash iniciar.sh` |

What it does, in order (`iniciar.ps1` and `iniciar.sh` run the same steps):

1. **Docker.** Checks that Docker answers. If Docker Desktop is closed, it opens it and waits.
2. **Public certificate.** Installs mkcert if it is missing: `winget` on Windows, Homebrew on macOS; on Linux it prints the `apt`/`dnf`/`pacman` command and stops. Then:
   - Runs `mkcert -install`. The first time, Windows asks you to confirm trusting the CA (click **Yes**); macOS and Linux may ask for your password.
   - Creates `certs/edge/tls.crt` and `tls.key` for `localhost 127.0.0.1 ::1 10.0.2.2`, only if they don't exist.
   - Copies the **public** mkcert CA certificate to `certs/ca-desarrollo.crt`. The CA private key (`rootCA-key.pem`) never leaves the mkcert folder.
3. **Data safety.** If there is no `.env` but database volumes for the Compose project already exist, it stops: a new `.env` would have new passwords that those databases reject. It never deletes volumes.
4. **`.env` and internal certificates.** A one-shot container runs `scripts/preparar_entorno.py`. The container is built from `scripts/Dockerfile.preparar` (Python + `cryptography`), so Python is not needed on the host.
   - It creates `.env` from `.env.example` or, if `.env` exists, only fills keys that are missing or empty. It never changes a value you already have.
   - It takes the defaults from `.env.example`, generates the secrets left empty there (`JWT_SECRET`, database and RabbitMQ passwords; letters and digits only) and derives `WS_ALLOWED_ORIGINS` from `FRONTEND_HTTPS_PORT`. Secrets are never printed.
   - It runs `backend/reverse-proxy/secure-channel/generar_certs_internos.py`, which never overwrites an existing CA or certificate.
   - It checks that `certs/edge/tls.crt` is signed by this machine's mkcert CA, covers the required names and is not expiring.
5. **Images.** `docker compose build`. If the parallel build fails (with little free RAM BuildKit can abort with `context deadline exceeded`), it rebuilds one image at a time; the cache keeps what was already built.
6. **Containers.** `docker compose up -d --wait`, retried every 15 s for up to 15 minutes. On a first install the databases take minutes to initialize and some services (or RabbitMQ) fail their first start and recover on restart, but Compose gives up as soon as a dependency is unhealthy; each new attempt starts whatever has its dependencies ready. If a service still is not healthy, it shows `docker compose ps` and the command to read its logs.
7. Prints the addresses: web `https://localhost:8443`, Android emulator `https://10.0.2.2:8444/`.

It is safe to run again, for example after every `git pull`: new variables in `.env.example` are added and nothing else changes.

| Option (Windows / macOS-Linux) | Use |
|---|---|
| `-IpLan 192.168.0.14` / `--ip-lan 192.168.0.14` | Open the app from a phone or another computer on the LAN. Adds the IP to the certificate and `https://<ip>:8443` to `WS_ALLOWED_ORIGINS`. |
| `-SinArrancar` / `--sin-arrancar` | Prepare `.env` and certificates without starting the containers. |
| `-RenovarCertificado` / `--renovar-certificado` | Regenerate `certs/edge`, for example after reinstalling mkcert or when the certificate came from another machine. |

Notes:
- Chrome and Edge use the Windows/macOS trust store. On Linux, `mkcert -install` also updates the Firefox/Chrome NSS stores if `certutil` (`libnss3-tools` / `nss-tools`) is installed. Restart the browser after the first run.
- On macOS/Linux the script makes `certs/edge/tls.key` readable (`644`), because the WAF runs as the unprivileged `nginx` user (uid 101) and reads it from a bind mount. `certs/` is ignored by Git.

## Manual setup

The rest of this guide describes the same steps by hand. The commands follow the Windows + Docker Desktop + PowerShell development setup; Linux and macOS users may need to adapt package installation and file permissions.

### Prerequisites

- Docker Desktop or Docker Engine with Compose v2.
- Python 3 and `pip`.
- `mkcert` for a trusted local development certificate.
- Android Studio and an emulator for the mobile client.

### Environment setup

Create `.env` from `.env.example` and fill in the secrets left empty (`JWT_SECRET` and the passwords); the other keys already have development defaults. Do not overwrite an existing `.env` without preserving its local values.

Important groups of variables:

- Public entry ports: `FRONTEND_PORT`, `FRONTEND_HTTPS_PORT`, `MOBILE_HTTPS_PORT`.
- TLS/HSTS: `HSTS_MAX_AGE`, `EDGE_TLS_DIR`, `INTERNAL_CA_CERT`, `INTERNAL_WEB_TLS_DIR`, `INTERNAL_MOBILE_TLS_DIR`.
- Authentication: `JWT_SECRET`, `JWT_ALGORITHM`, `COOKIE_SECURE`, `WS_ALLOWED_ORIGINS`.
- Databases and messaging: MySQL, MongoDB, PostgreSQL, and RabbitMQ credentials/database names.
- Application behavior: tutor/engine, analysis worker, timeout worker, and multiplayer settings.

`JWT_SECRET` must be at least 32 bytes and `JWT_ALGORITHM` must be `HS256`. In the development setup with web HTTPS on port 8443, use `WS_ALLOWED_ORIGINS=https://localhost:8443` and `COOKIE_SECURE=true`. Set `HSTS_MAX_AGE=0` for localhost development; configure HSTS deliberately for a real domain.

### Development certificates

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

These paths are already the defaults in `.env.example`:

```dotenv
EDGE_TLS_DIR=./certs/edge
INTERNAL_CA_CERT=./certs/internal/ca/ca.crt
INTERNAL_WEB_TLS_DIR=./certs/internal/reverse-proxy-web
INTERNAL_MOBILE_TLS_DIR=./certs/internal/reverse-proxy-mobile
```

`certs/` and private-key extensions are ignored by Git. Do not share `certs/`, `rootCA-key.pem`, `ca.key`, `tls.key`, or any other private key. The public development CA must be trusted by the host browser. For the Android debug build and the verification scripts, copy the public CA certificate to `certs/ca-desarrollo.crt`:

```powershell
Copy-Item "$(mkcert -CAROOT)\rootCA.pem" certs\ca-desarrollo.crt
```

For another client device, include the host's reachable IP or DNS name in the development certificate SANs and adjust `WS_ALLOWED_ORIGINS` to the exact browser origin.

### Validate and start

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

The debug build bundles the development CA. The Gradle task `configurarRedDebug` (`mobile/app/build.gradle.kts`):
- copies `certs/ca-desarrollo.crt` (left there by `iniciar`) into the debug resources as `@raw/ca_desarrollo`;
- generates the debug network configuration from `mobile/app/src/debug/network_security_config.plantilla.xml`, adding that CA to the trusted ones.

No CA has to be installed in the emulator. If `certs/ca-desarrollo.crt` is missing, the build prints a warning and the app trusts only system and user-installed CAs. The release build is not affected.

Installing the CA by hand still works, for example on a device whose app was built without `certs/ca-desarrollo.crt`. Export the local mkcert root CA to the emulator:

```powershell
adb push "$(mkcert -CAROOT)\rootCA.pem" /sdcard/Download/insightful-dev-ca.pem
```

On the emulator, open Settings → Security (or Security & privacy) → Encryption & credentials → Install a certificate → CA certificate, and select `insightful-dev-ca.pem`.

The debug Android network configuration trusts the system CAs, the bundled development CA and user-installed CAs. The release configuration trusts only system CAs and requires a URL beginning with `https://`. Do not disable certificate or hostname verification.

For a physical device, run `iniciar.cmd -IpLan <host LAN IP>` (adds the IP to the certificate) and install with `.\gradlew installDebug -PinsightfulDebugBaseUrl=https://<host LAN IP>:8444/`.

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

With the stack running, install the compatible WebSocket client dependency and run the verifier. `TLS_CA_FILE` defaults to `certs/ca-desarrollo.crt`; set it only to use another CA file, for example `$env:TLS_CA_FILE = "$(mkcert -CAROOT)\rootCA.pem"`.

```powershell
python -m pip install "websockets<14"
python backend\reverse-proxy\secure-channel\verificar_canal_seguro.py
```

The `--control-negativo-upstream` option intentionally recreates the web reverse proxy with invalid upstream certificate material to check that the WAF rejects it. Use that option only in a disposable development/test environment.

## Production notes

The local mkcert CA is not a production certificate authority. For a public deployment, use a certificate issued by a publicly trusted CA, configure the real hostnames in the certificate and `WS_ALLOWED_ORIGINS`, set `COOKIE_SECURE=true`, and use an appropriate non-zero HSTS policy. The Android release build must use a production HTTPS base URL with a certificate trusted by the Android system store.
