"""Escenario de Fiabilidad 4 (Circuit Breaker) contra el stack en Docker Compose.

    python medir_circuit_breaker.py                      # etiqueta "con-cb"
    python medir_circuit_breaker.py --etiqueta sin-cb    # línea base (gateways con CB_FAILURE_THRESHOLD=0)

Necesita el stack levantado (docker compose up -d), httpx y el CLI de docker. Entra por los WAF (web
https://127.0.0.1:FRONTEND_HTTPS_PORT/api y móvil https://127.0.0.1:MOBILE_HTTPS_PORT), validando el certificado
con TLS_CA_FILE (por defecto certs/ca-desarrollo.crt, la deja iniciar.cmd / iniciar.sh).

Por cada entrada (web y móvil):
  1. Normal: N_NORMAL peticiones a /profile/me (latencia de referencia).
  2. Falla: `docker pause profile-stats-component` (el servicio queda colgado: las conexiones abren pero nunca
     responde, el peor caso para un timeout). Se lanzan N_FAILING peticiones seguidas a /profile/me y se mide
     estado y latencia de cada una. Esperado con Circuit Breaker: las primeras CB_FAILURE_THRESHOLD tardan
     ~HTTP_TIMEOUT y las demás responden 503 en milisegundos. Sin Circuit Breaker: todas tardan ~HTTP_TIMEOUT.
     En medio se consulta /games (Game Logic, otro circuito): debe seguir respondiendo 200.
  3. Recuperación: `docker unpause` y se consulta /profile/me cada 0,5 s hasta el primer 200.
El servicio se reanuda siempre (también si el script falla o se interrumpe).

Los resultados se agregan a docs/evidencias/resultados-circuit-breaker.json bajo la etiqueta indicada.
"""

import argparse
import json
import os
import ssl
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

HOST = os.getenv("PROXY_HOST", "127.0.0.1")  # no "localhost": en Windows prueba IPv6 primero
WEB_PORT = int(os.getenv("FRONTEND_HTTPS_PORT", "8443"))
MOBILE_PORT = int(os.getenv("MOBILE_HTTPS_PORT", "8444"))
ROOT = Path(__file__).resolve().parents[3]
CA_FILE = os.getenv("TLS_CA_FILE") or str(ROOT / "certs" / "ca-desarrollo.crt")
OUT_FILE = Path(os.getenv("CB_RESULTS_FILE") or ROOT / "docs" / "evidencias" / "resultados-circuit-breaker.json")
SERVICE_CONTAINER = os.getenv("CB_SERVICE_CONTAINER", "profile-stats-component")
N_NORMAL = int(os.getenv("CB_N_NORMAL", "5"))
N_FAILING = int(os.getenv("CB_N_FAILING", "20"))
RECOVERY_LIMIT_S = float(os.getenv("CB_RECOVERY_LIMIT_S", "60"))
CLIENT_TIMEOUT = 70  # mayor que HTTP_TIMEOUT del gateway: se mide el gateway, no al cliente
PASSWORD = "Clave-Segura-123"

ENTRIES = {
    "web": {"port": WEB_PORT, "prefix": "/api", "gateway": "api-gateway-component"},
    "movil": {"port": MOBILE_PORT, "prefix": "", "gateway": "api-gateway-mobile"},
}

if not Path(CA_FILE).is_file():
    raise SystemExit(f"No existe {CA_FILE}: ejecuta iniciar.cmd / bash iniciar.sh, o define TLS_CA_FILE.")
SSL_CTX = ssl.create_default_context(cafile=CA_FILE)


def docker(*args: str) -> str:
    return subprocess.run(["docker", *args], check=True, capture_output=True, text=True).stdout.strip()


def gateway_env(container: str, name: str) -> str | None:
    try:
        return docker("exec", container, "printenv", name) or None
    except subprocess.CalledProcessError:
        return None


def make_client(entry: str) -> httpx.Client:
    """Cliente autenticado: la entrada web usa la cookie de sesión; la móvil, Bearer."""
    cfg = ENTRIES[entry]
    client = httpx.Client(
        base_url=f"https://{HOST}:{cfg['port']}{cfg['prefix']}", timeout=CLIENT_TIMEOUT, verify=SSL_CTX
    )
    username = "cb" + uuid.uuid4().hex[:10]
    r = client.post("/auth/register", json={"username": username, "password": PASSWORD})
    r.raise_for_status()
    r = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    r.raise_for_status()
    if entry == "movil":
        client.headers["Authorization"] = f"Bearer {r.json()['accessToken']}"
    return client


def timed_get(client: httpx.Client, path: str) -> dict:
    t = time.perf_counter()
    try:
        r = client.get(path)
        status = r.status_code
        try:
            code = r.json().get("error", {}).get("code")
        except (ValueError, AttributeError):
            code = None
    except httpx.HTTPError as exc:
        status, code = 0, type(exc).__name__
    return {"status": status, "code": code, "ms": round((time.perf_counter() - t) * 1000, 1)}


def summary(samples: list[dict]) -> dict:
    ms = sorted(s["ms"] for s in samples)
    if not ms:
        return {}
    return {
        "n": len(ms),
        "min_ms": ms[0],
        "mediana_ms": ms[len(ms) // 2],
        "max_ms": ms[-1],
        "total_s": round(sum(ms) / 1000, 1),
    }


def run_entry(entry: str) -> dict:
    cfg = ENTRIES[entry]
    print(f"\n== Entrada {entry} ==")
    client = make_client(entry)
    try:
        normal = [timed_get(client, "/profile/me") for _ in range(N_NORMAL)]
        print(f"  normal: {summary(normal)}")

        docker("pause", SERVICE_CONTAINER)
        paused_at = time.perf_counter()
        try:
            failing, others = [], []
            for i in range(N_FAILING):
                sample = timed_get(client, "/profile/me")
                failing.append(sample)
                print(f"  falla #{i + 1:02d}: {sample['status']} {sample['code']} {sample['ms']} ms")
                if i % 5 == 4:
                    others.append(timed_get(client, "/games"))
            pause_s = round(time.perf_counter() - paused_at, 1)
        finally:
            docker("unpause", SERVICE_CONTAINER)

        unpaused_at = time.perf_counter()
        recovery = []
        while time.perf_counter() - unpaused_at < RECOVERY_LIMIT_S:
            sample = timed_get(client, "/profile/me")
            recovery.append(sample)
            if sample["status"] == 200:
                break
            time.sleep(0.5)
        recovered = bool(recovery) and recovery[-1]["status"] == 200
        recovery_s = round(time.perf_counter() - unpaused_at, 1) if recovered else None
        print(f"  recuperación: {'sí' if recovered else 'NO'} en {recovery_s} s ({len(recovery)} peticiones)")
    finally:
        client.close()

    fast = [s for s in failing if s["ms"] < 1000]
    slow = [s for s in failing if s["ms"] >= 1000]
    return {
        "gateway": cfg["gateway"],
        "config": {
            "CB_FAILURE_THRESHOLD": gateway_env(cfg["gateway"], "CB_FAILURE_THRESHOLD"),
            "CB_OPEN_SECONDS": gateway_env(cfg["gateway"], "CB_OPEN_SECONDS"),
            "HTTP_TIMEOUT": gateway_env(cfg["gateway"], "HTTP_TIMEOUT"),
        },
        "normal": {"resumen": summary(normal), "muestras": normal},
        "falla": {
            "duracion_s": pause_s,
            "lentas_(>=1s)": len(slow),
            "rapidas_(<1s)": len(fast),
            "resumen_lentas": summary(slow),
            "resumen_rapidas": summary(fast),
            "todas_503": all(s["status"] == 503 for s in failing),
            "muestras": failing,
        },
        "otro_servicio_durante_falla": {
            "ruta": "/games",
            "todas_200": all(s["status"] == 200 for s in others),
            "muestras": others,
        },
        "recuperacion": {"recupero": recovered, "segundos": recovery_s, "peticiones": len(recovery)},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--etiqueta", default="con-cb", help="nombre de esta corrida en el JSON (con-cb, sin-cb, ...)")
    parser.add_argument("--entradas", default="web,movil", help="entradas a medir, separadas por coma")
    args = parser.parse_args()

    result = {
        "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "servicio_detenido": SERVICE_CONTAINER,
        "entradas": {e: run_entry(e) for e in args.entradas.split(",") if e in ENTRIES},
    }

    data = json.loads(OUT_FILE.read_text(encoding="utf-8")) if OUT_FILE.is_file() else {}
    data[args.etiqueta] = result
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"\nResultados en {OUT_FILE} (etiqueta {args.etiqueta})")


if __name__ == "__main__":
    main()
