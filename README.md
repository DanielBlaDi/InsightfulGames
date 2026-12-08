# InsightfulGames
This is a web-based platform where users can learn and play chess, Go, and Shogi. Initially focused on chess, it offers single-player and multiplayer modes and an AI-powered tutor that analyzes moves, explains mistakes, and provides personalized guidance to help players improve.

The project uses a container-oriented architecture with a frontend, an API gateway, backend services, and databases. Docker Compose provides a unified way to build, configure, and run the application.
## Table of Contents
- [Quick start](#quick-start)
- [Prerequisites](#prerequisites)
- [Installation and Setup](#installation-and-setup)
- [Running the Application](#running-the-application)
- [Accessing the Application](#accessing-the-application)
- [Verifying the Services](#verifying-the-services)
- [Stopping the Application](#stopping-the-application)
## Quick start
You only need [Docker Desktop](https://www.docker.com/products/docker-desktop/) installed. From the repository root:

```powershell
.\iniciar.cmd        # Windows (or double-click iniciar.cmd)
```
```bash
bash iniciar.sh      # macOS / Linux
```

The script does everything else:
1. Opens Docker Desktop if it is closed.
2. Installs mkcert if it is missing and trusts its development CA. On the first run Windows shows a security prompt; click **Yes**.
3. Creates `.env`, generating the passwords and `JWT_SECRET`, and the TLS certificates.
4. Starts every container.

Then open **https://localhost:8443**. Run it again after every `git pull`: it adds the variables that are new in `.env.example`, keeps every value you already have and never deletes data. For the Android app, open `mobile/` in Android Studio and press *Run*; the debug build bundles the development CA, so you don't install it in the emulator. Options (`-IpLan` for a phone on the LAN, `-SinArrancar`, `-RenovarCertificado`) and the manual steps are in [docs/deployment.md](docs/deployment.md).

The sections below describe the manual Docker Compose workflow.
## Prerequisites
Install the following software before proceeding:
- [Git](https://git-scm.com/downloads) — to clone the repository.
- [Docker Desktop](https://www.docker.com/products/docker-desktop/) or Docker Engine — to build and run containers.
- **Docker Compose v2** — available as `docker compose` in supported Docker installations.
Verify the installation:
```bash
git --version
docker --version
docker compose version
```
Make sure Docker is running before starting the application.
The host must also have sufficient resources for the configured services and any required ports available.
## Installation and Setup
### 1. Clone the repository 

Clone the repository and switch to the `main` branch:

```bash
git clone --branch main https://github.com/DanielBlaDi/InsightfulGames.git
cd InsightfulGames
```
### 2. Configure environment variables
**Important:** The application may not start correctly if required variables are missing or incorrectly configured.
Create the local environment file from the provided template:
```bash
cp .env.example .env
```
On Windows PowerShell, use:
```powershell
Copy-Item .env.example .env
```
Review `.env.example` and configure the required values in `.env` according to the project's configuration. Environment variables may include database credentials, service configuration, secrets, and application settings. Use the variable names and expected values defined by the project. Do not invent missing variables or commit real credentials to Git.
### 3. Check the Docker Compose configuration
From the repository root, validate the Compose configuration:
```bash
docker compose config --quiet
```
If validation fails, review the error message and check the `.env` configuration before proceeding. 
## Running the Application
### 1. Build and start the services
From the directory containing `compose.yaml`, run:
```bash
docker compose up --build -d
```
This command builds the images defined by the Compose configuration when necessary and starts the services in detached mode. The first startup may take several minutes, depending on the number of services, image downloads, and database initialization tasks.
### 2. Check the container status
Run:
```bash
docker compose ps
```
Review the status of the configured services and check whether any containers have exited or are restarting.
### 3. Inspect the logs
If a service fails to start, inspect its logs and resolve the reported configuration or startup error.

To follow the logs from all services:
```bash
docker compose logs -f
```
To inspect the most recent log entries:
```bash
docker compose logs --tail=100
```
Press `Ctrl+C` to stop following the logs. This does not stop the containers.
## Accessing the Application
Once the front-end container is running and its dependencies are ready, open the following address in your browser: *https://localhost:8443*. The application should display the Insightful Games interface.

Use the authentication flow to access the app. If running the first time, a new account needs to be registered.
## Stopping the Application
To stop the application and remove its Compose-managed containers and networks, run:
```bash
docker compose down
```
Named volumes are retained by default, so database data stored in those volumes is normally preserved.

To start the application again, use:
```bash
docker compose up -d
```
If you have changed the application code or its Docker build configuration and need to rebuild the images, use:
```bash
docker compose up --build -d
```
**Warning:** Avoid `docker compose down -v` unless you intentionally want to remove the Compose-managed named volumes as well. This can permanently delete locally persisted database data.
## Mobile app (Android)
The Android app lives in `mobile/` and talks only to the **mobile gateway** (`Backend/api-gateway-mobile/`), reached over HTTPS through `waf-mobile` and `reverse-proxy-mobile` (port `MOBILE_HTTPS_PORT`, 8444 by default). The gateway calls Auth, Profile/Stats and Game Logic directly (it does not go through the web gateway). It shows profile, statistics, game history and game details, plays local (two players, same phone) games and can delete the account; it does not play vs the bot or online multiplayer.

The data flow is described as:
```
Android app ══HTTPS :8444══▶ waf-mobile ══HTTPS══▶ reverse-proxy-mobile ──▶ api-gateway-mobile ──▶ Auth · Profile/Stats · Game Logic · Tutor (account deletion) · Single Player hub (publish)
Browser     ══HTTPS :8443══▶ waf-web    ══HTTPS══▶ reverse-proxy-web    ──▶ frontend / api-gateway-component ──▶ services
```
To deploy this instance, follow:
1. Run `iniciar.cmd` (Windows) or `bash iniciar.sh` (macOS/Linux) from the repository root. It creates the certificates and `.env`, and starts the stack.
2. Open `mobile/` in Android Studio and run it (emulator: `BASE_URL` is already `https://10.0.2.2:8444/`). The debug build bundles the development CA from `certs/ca-desarrollo.crt`, so it is not installed in the emulator by hand. See `mobile/README.md`.
Profile and statistics come from the Profile/Stats service. Right after registering, the profile appears once the `user.registered` event is consumed (about a second); until then the app shows "No disponible en este momento" with a retry button.
To execute the test suite, run:
```
cd Backend/api-gateway-mobile && pip install -r requirements-dev.txt && pytest -q
```
## Seguridad perimetral: WAF Web y Mobile + Secure Channel
Insightful Games uses two independent WAFs, based on OWASP ModSecurity CRS. Each WAF terminates TLS to inspect petitions and opens a new certified HTTPS connection with verified names with its corresponding reverse proxy. The reverse proxy also communicates with the API Gateways with HTTP in the private networks.
- **Web Architecture**: Web Browser -> HTTPS/WSS -> WAF Web (8443) -> HTTPS -> Reverse Proxy Web -> Front-End / API Gateway Web
- **Arquitectura Mobile**: Android Application -> HTTPS -> WAF Mobile (8444; no HTTP) -> HTTPS -> Reverse Proxy Mobile -> API Gateway Mobile
### Security Controls
- ModSecurity with OWASP Core Rule Set enabled (defaultparanoia and thresholds)
- SQL Injection Patterns and XSS block
- Allowed Methods: web `GET HEAD POST OPTIONS PATCH DELETE`; android `GET HEAD POST OPTIONS DELETE`
- The client's TLS 1.2/1.3 is sent to WAF, which forwards it to the reverse proxy (with both internal CA and name verified).
- Public and intern certificates are separated, read-only, and not commited to Git
- The web and mobile versions have their own WAF and Reverse-Proxies
- Reverse proxies have Internal route protection, rate limiting and *X-User-Id* filtering
- Web supports Secure Web Socket (WSS)
