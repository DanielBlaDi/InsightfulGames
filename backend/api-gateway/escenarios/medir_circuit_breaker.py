"""Escenario de Fiabilidad 4 (Circuit Breaker), en Docker Compose o en el clúster Kubernetes.

    python medir_circuit_breaker.py                      # Compose, etiqueta "con-cb"
    python medir_circuit_breaker.py --etiqueta sin-cb    # línea base (gateways con CB_FAILURE_THRESHOLD=0)
    python medir_circuit_breaker.py --modo kubectl       # clúster: NetworkPolicy que bloquea el servicio
    python medir_circuit_breaker.py --modo manual        # clúster: tú rompes el servicio (p. ej. apagas la VPN
                                                         # del PC que lo corre) y el script espera tu Enter

Necesita httpx y, según el modo, el CLI de docker o de kubectl. Entra por los WAF (web
https://PROXY_HOST:FRONTEND_HTTPS_PORT/api y móvil https://PROXY_HOST:MOBILE_HTTPS_PORT), validando el
certificado con TLS_CA_FILE (por defecto certs/ca-desarrollo.crt, la deja iniciar.cmd / iniciar.sh). Contra el
clúster: PROXY_HOST = dirección de la entrada del clúster y TLS_CA_FILE = CA de su certificado.

Cómo se rompe el servicio (--modo o CB_FAULT_MODE):
  docker   `docker pause CB_SERVICE_CONTAINER` / `docker unpause` (por defecto, Compose).
  kubectl  aplica una NetworkPolicy que descarta todo el tráfico de entrada a los pods con CB_K8S_SELECTOR
           (por defecto app=profile-stats-component) en CB_K8S_NAMESPACE (por defecto el del contexto actual),
           y la borra al terminar. Requiere un CNI que aplique NetworkPolicy (k3s la trae). Las conexiones ya
           abiertas pueden seguir vivas: tras aplicarla se esperan CB_FAULT_SETTLE_S segundos (por defecto 8,
           más que el keep-alive de httpx en el gateway) antes de medir.
  manual   el script pide que rompas el servicio y pulses Enter, y luego que lo restablezcas.
  comando  ejecuta CB_FAULT_CMD para romper y CB_RECOVER_CMD para restablecer (en la shell del sistema).
`kubectl scale --replicas=0` no sirve: sin pods la conexión se rechaza al instante y no se ve la diferencia
de tiempos con y sin Circuit Breaker. Con varias réplicas del gateway cada una tiene su propio circuito, así
que habrá unas CB_FAILURE_THRESHOLD peticiones lentas por réplica antes de que todas respondan rápido.

Por cada entrada (web y móvil):
  1. Normal: N_NORMAL peticiones a /profile/me (latencia de referencia).
  2. Falla: se rompe el servicio (queda colgado: no responde, el peor caso para un timeout). Se lanzan
     N_FAILING peticiones seguidas a /profile/me y se mide estado y latencia de cada una. Esperado con Circuit
     Breaker: las primeras CB_FAILURE_THRESHOLD tardan ~HTTP_TIMEOUT (o ~HTTP_CONNECT_TIMEOUT si la conexión
     ni siquiera abre) y las demás responden 503 en milisegundos. Sin Circuit Breaker: todas tardan eso.
     En medio se consulta /games (Game Logic, otro circuito): debe seguir respondiendo 200.
  3. Recuperación: se restablece el servicio y se consulta /profile/me cada 0,5 s hasta el primer 200.
El servicio se restablece siempre (también si el script falla o se interrumpe), salvo en modo manual.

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
K8S_NAMESPACE = os.getenv("CB_K8S_NAMESPACE", "")
K8S_SELECTOR = os.getenv("CB_K8S_SELECTOR", "app=profile-stats-component")
K8S_POLICY = "cb-escenario-bloqueo"
FAULT_SETTLE_S = os.getenv("CB_FAULT_SETTLE_S")
FAULT_CMD = os.getenv("CB_FAULT_CMD", "")
RECOVER_CMD = os.getenv("CB_RECOVER_CMD", "")
N_NORMAL = int(os.getenv("CB_N_NORMAL", "5"))
N_FAILING = int(os.getenv("CB_N_FAILING", "20"))
RECOVERY_LIMIT_S = float(os.getenv("CB_RECOVERY_LIMIT_S", "60"))
CLIENT_TIMEOUT = 70  # mayor que HTTP_TIMEOUT del gateway: se mide el gateway, no al cliente
PASSWORD = "Clave-Segura-123"

ENTRIES = {
    "web": {"port": WEB_PORT, "prefix": "/api", "gateway": os.getenv("CB_GATEWAY_WEB", "api-gateway-component")},
    "movil": {"port": MOBILE_PORT, "prefix": "", "gateway": os.getenv("CB_GATEWAY_MOBILE", "api-gateway-mobile")},
}
GATEWAY_VARS = ("CB_FAILURE_THRESHOLD", "CB_OPEN_SECONDS", "HTTP_TIMEOUT", "HTTP_CONNECT_TIMEOUT")

if not Path(CA_FILE).is_file():
    raise SystemExit(f"No existe {CA_FILE}: ejecuta iniciar.cmd / bash iniciar.sh, o define TLS_CA_FILE.")
SSL_CTX = ssl.create_default_context(cafile=CA_FILE)


def run_cmd(args: list[str], stdin: str | None = None) -> str:
    return subprocess.run(args, input=stdin, check=True, capture_output=True, text=True).stdout.strip()


def docker(*args: str) -> str:
    return run_cmd(["docker", *args])


def kubectl(*args: str, stdin: str | None = None) -> str:
    ns = ["-n", K8S_NAMESPACE] if K8S_NAMESPACE else []
    return run_cmd(["kubectl", *ns, *args], stdin=stdin)


def network_policy() -> str:
    """NetworkPolicy sin reglas de entrada: los pods seleccionados no reciben tráfico (se descarta)."""
    labels = dict(pair.split("=", 1) for pair in K8S_SELECTOR.split(",") if "=" in pair)
    if not labels:
        raise SystemExit(f"CB_K8S_SELECTOR inválido: {K8S_SELECTOR!r} (formato clave=valor[,clave=valor])")
    return json.dumps({
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"name": K8S_POLICY, "labels": {"creado-por": "medir_circuit_breaker"}},
        "spec": {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress"]},
    })


class Fault:
    """Rompe y restablece el servicio según el modo elegido."""

    def __init__(self, mode: str):
        self.mode = mode
        default_settle = {"kubectl": 8.0}.get(mode, 0.0)
        self.settle_s = float(FAULT_SETTLE_S) if FAULT_SETTLE_S else default_settle
        if mode == "comando" and not (FAULT_CMD and RECOVER_CMD):
            raise SystemExit("Modo comando: define CB_FAULT_CMD y CB_RECOVER_CMD.")

    def describe(self) -> str:
        return {
            "docker": f"docker pause {SERVICE_CONTAINER}",
            "kubectl": f"NetworkPolicy {K8S_POLICY} sobre {K8S_SELECTOR}",
            "manual": "manual",
            "comando": FAULT_CMD,
        }[self.mode]

    def break_service(self) -> None:
        if self.mode == "docker":
            docker("pause", SERVICE_CONTAINER)
        elif self.mode == "kubectl":
            kubectl("apply", "-f", "-", stdin=network_policy())
        elif self.mode == "manual":
            input("  >> Rompe el servicio ahora (p. ej. apaga la VPN del PC que lo corre) y pulsa Enter... ")
        else:
            subprocess.run(FAULT_CMD, shell=True, check=True)
        if self.settle_s:
            print(f"  esperando {self.settle_s:g} s a que la falla se aplique y caduquen las conexiones abiertas")
            time.sleep(self.settle_s)

    def restore_service(self) -> None:
        if self.mode == "docker":
            docker("unpause", SERVICE_CONTAINER)
        elif self.mode == "kubectl":
            kubectl("delete", "networkpolicy", K8S_POLICY, "--ignore-not-found")
        elif self.mode == "manual":
            input("  >> Restablece el servicio (p. ej. vuelve a conectar la VPN) y pulsa Enter... ")
        else:
            subprocess.run(RECOVER_CMD, shell=True, check=True)

    def gateway_env(self, gateway: str, name: str) -> str | None:
        """Lee la configuración del gateway (para dejarla en la evidencia); None si no se puede."""
        tries = [["docker", "exec", gateway, "printenv", name]]
        if self.mode != "docker":
            ns = ["-n", K8S_NAMESPACE] if K8S_NAMESPACE else []
            tries.insert(0, ["kubectl", *ns, "exec", f"deploy/{gateway}", "--", "printenv", name])
        for args in tries:
            try:
                return run_cmd(args) or None
            except (subprocess.CalledProcessError, FileNotFoundError):
                continue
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


def run_entry(entry: str, fault: Fault) -> dict:
    cfg = ENTRIES[entry]
    print(f"\n== Entrada {entry} ==")
    client = make_client(entry)
    try:
        normal = [timed_get(client, "/profile/me") for _ in range(N_NORMAL)]
        print(f"  normal: {summary(normal)}")

        fault.break_service()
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
            fault.restore_service()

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
        "config": {name: fault.gateway_env(cfg["gateway"], name) for name in GATEWAY_VARS},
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
    parser.add_argument(
        "--modo", default=os.getenv("CB_FAULT_MODE", "docker"), choices=["docker", "kubectl", "manual", "comando"],
        help="cómo se rompe el servicio (ver arriba)",
    )
    args = parser.parse_args()
    fault = Fault(args.modo)

    result = {
        "fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "modo": args.modo,
        "falla": fault.describe(),
        "entradas": {e: run_entry(e, fault) for e in args.entradas.split(",") if e in ENTRIES},
    }

    data = json.loads(OUT_FILE.read_text(encoding="utf-8")) if OUT_FILE.is_file() else {}
    data[args.etiqueta] = result
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    OUT_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"\nResultados en {OUT_FILE} (etiqueta {args.etiqueta})")


if __name__ == "__main__":
    main()
