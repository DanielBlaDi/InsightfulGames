#!/usr/bin/env python3
"""Demostración en vivo PS1 (Load Balancer): la misma carga con 1 o con 3 réplicas del gateway web.

Se corre en PC-A, con kubectl apuntando al clúster y k6 instalado:

    python3 ps1.py 1     # gateway web con 1 réplica
    python3 ps1.py 3     # gateway web con 3 réplicas

Qué hace:
  1. Deja api-gateway-component en el número de réplicas pedido y espera a que estén listas en el Service.
  2. Inicia sesión con una cuenta de prueba de ~/.config/ig-pruebas/cuentas.json (permisos 600).
     El token solo se guarda en una carpeta temporal privada que se borra al terminar.
  3. Lanza k6 durante 20 s a 40 solicitudes/s por el WAF (partidas, perfil y estadísticas).
     Cada solicitud lleva una marca (lb_run, lb_sample) en la consulta.
  4. Cuenta la marca en el log de cada réplica y muestra una tabla: réplica, nodo, solicitudes y porcentaje.

El gateway queda con las réplicas pedidas. Para volver a 3:
    kubectl -n insightfulgames scale deployment/api-gateway-component --replicas=3
Solo usa la biblioteca estándar de Python.
"""

import argparse
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

NS = os.environ.get("IG_NAMESPACE", "insightfulgames")
GATEWAY = "api-gateway-component"
SELECTOR = f"app.kubernetes.io/name={GATEWAY}"
CUENTAS = Path.home() / ".config" / "ig-pruebas" / "cuentas.json"
ORIGEN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")

# Script de k6. Sin handleSummary, k6 imprime su resumen normal (http_req_failed, http_req_duration...).
K6_SCRIPT = r"""
import http from 'k6/http';
import { check } from 'k6';
import exec from 'k6/execution';

const WEB = __ENV.DEMO_WEB;
const RUN = __ENV.DEMO_RUN;
const TOKEN = JSON.parse(open(__ENV.DEMO_SESION)).token;
const TASA = Number(__ENV.DEMO_TASA);
const SEGUNDOS = Number(__ENV.DEMO_SEGUNDOS);

export const options = {
  maxRedirects: 0,
  noConnectionReuse: __ENV.DEMO_NUEVAS === '1',
  summaryTrendStats: ['avg', 'min', 'med', 'p(95)', 'max'],
  scenarios: {
    ps1: {
      executor: 'constant-arrival-rate',
      rate: TASA,
      timeUnit: '1s',
      duration: `${SEGUNDOS}s`,
      preAllocatedVUs: TASA,
      maxVUs: TASA * 5,
      gracefulStop: '15s',
    },
  },
};

const RUTAS = [
  ['/api/games?limit=20', 'GET /api/games'],
  ['/api/profile/me', 'GET /api/profile/me'],
  ['/api/games?limit=20', 'GET /api/games'],
  ['/api/stats/me', 'GET /api/stats/me'],
];

export default function () {
  const id = exec.scenario.iterationInTest;
  const [ruta, nombre] = RUTAS[id % RUTAS.length];
  const separador = ruta.includes('?') ? '&' : '?';
  const r = http.get(`${WEB}${ruta}${separador}lb_run=${RUN}&lb_sample=${id}`, {
    headers: { Cookie: `session=${TOKEN}` },
    tags: { name: nombre },
    timeout: '15s',
  });
  check(r, { 'respuesta 200': (x) => x.status === 200 });
}
"""


def kubectl(*args, timeout=30):
    r = subprocess.run(["kubectl", "-n", NS, "--request-timeout=10s", *args],
                       capture_output=True, text=True, timeout=timeout)
    if r.returncode:
        raise RuntimeError(f"kubectl {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def kjson(*args):
    return json.loads(kubectl(*args, "-o", "json"))


def origen_del_cluster():
    datos = kjson("get", "configmap", "insightfulgames-acceso").get("data", {})
    for origen in datos.get("WS_ALLOWED_ORIGINS", "").split(","):
        if ORIGEN.fullmatch(origen.strip()):
            return origen.strip()
    sys.exit("WS_ALLOWED_ORIGINS no tiene un origen https://<pc>.<tailnet>.ts.net:30443.")


def pods_gateway():
    return [p for p in kjson("get", "pods", "-l", SELECTOR)["items"] if not p["metadata"].get("deletionTimestamp")]


def listo(pod):
    return any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions", []))


def endpoints_listos():
    slices = kjson("get", "endpointslices", "-l", f"kubernetes.io/service-name={GATEWAY}")
    return {e["targetRef"]["name"] for s in slices["items"] for e in s.get("endpoints") or []
            if e.get("targetRef") and e.get("conditions", {}).get("ready") is True
            and e["conditions"].get("terminating") is not True}


def escalar(replicas):
    if any(h["spec"]["scaleTargetRef"]["name"] == GATEWAY for h in kjson("get", "hpa")["items"]):
        sys.exit("Un HPA controla las réplicas del gateway; esta demostración no lo escala.")
    actual = kjson("get", "deployment", GATEWAY)["spec"].get("replicas")
    if actual != replicas:
        print(f"Escalando {GATEWAY}: {actual} -> {replicas} réplica(s)...", flush=True)
        kubectl("scale", f"deployment/{GATEWAY}", f"--replicas={replicas}")
    limite = time.monotonic() + 180
    while True:
        pods = pods_gateway()
        nombres = {p["metadata"]["name"] for p in pods}
        if len(pods) == replicas and all(listo(p) for p in pods) and endpoints_listos() == nombres:
            return pods
        if time.monotonic() > limite:
            sys.exit(f"El gateway no quedó con {replicas} réplica(s) lista(s) en 3 minutos. Revise:\n"
                     f"  kubectl -n {NS} get pods -l {SELECTOR} -o wide")
        time.sleep(2)


def leer_cuenta(indice):
    """Acepta una lista de cuentas o un objeto con una lista; cada cuenta con usuario y clave."""
    try:
        info = CUENTAS.stat()
    except FileNotFoundError:
        sys.exit(f"No existe {CUENTAS}.")
    if stat.S_IMODE(info.st_mode) & 0o077:
        sys.exit(f"{CUENTAS} debe tener permisos 600 (chmod 600 {CUENTAS}).")
    datos = json.loads(CUENTAS.read_text(encoding="utf-8"))
    campos = {"username", "usuario", "user", "email", "correo", "password", "clave", "contrasena", "contraseña", "pass"}
    if isinstance(datos, dict):
        listas = [v for v in datos.values() if isinstance(v, list)]
        if campos & set(datos):
            datos = [datos]
        elif listas:
            datos = listas[0]
        elif all(isinstance(v, str) for v in datos.values()):
            datos = [{"username": u, "password": c} for u, c in datos.items()]
        else:
            datos = [datos]
    cuentas = []
    for c in datos if isinstance(datos, list) else []:
        if isinstance(c, dict):
            usuario = next((c[k] for k in ("username", "usuario", "user", "email", "correo") if c.get(k)), None)
            clave = next((c[k] for k in ("password", "clave", "contrasena", "contraseña", "pass") if c.get(k)), None)
            if usuario and clave:
                cuentas.append((usuario, clave))
    if not cuentas:
        sys.exit(f"No se reconoció ninguna cuenta (usuario y clave) en {CUENTAS}.")
    if indice >= len(cuentas):
        sys.exit(f"{CUENTAS} tiene {len(cuentas)} cuenta(s); use --cuenta entre 0 y {len(cuentas) - 1}.")
    return cuentas[indice]


def iniciar_sesion(origen, usuario, clave):
    partes = urlsplit(origen)
    conexion = http.client.HTTPSConnection(partes.hostname, partes.port, timeout=15)
    try:
        conexion.request("POST", "/api/auth/login", body=json.dumps({"username": usuario, "password": clave}),
                         headers={"Content-Type": "application/json"})
        r = conexion.getresponse()
        cuerpo = r.read()
    finally:
        conexion.close()
    if r.status != 200:
        sys.exit(f"El inicio de sesión de la cuenta de prueba respondió HTTP {r.status}.")
    token = json.loads(cuerpo).get("accessToken", "")
    if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
        sys.exit("El inicio de sesión no devolvió un token utilizable.")
    return token


def contar_por_replica(pods, marca, desde):
    patron = re.compile(rf"lb_run={re.escape(marca)}&lb_sample=(\d+)")
    conteo, fallidos = {}, []
    for nombre in pods:
        try:
            log = kubectl("logs", nombre, f"--since-time={desde}", timeout=60)
        except (RuntimeError, subprocess.TimeoutExpired):
            fallidos.append(nombre)
            continue
        conteo[nombre] = len({m.group(1) for m in patron.finditer(log)})
    return conteo, fallidos


def main():
    cli = argparse.ArgumentParser(description="Demostración PS1: Load Balancer del gateway web.")
    cli.add_argument("replicas", type=int, choices=(1, 3), help="réplicas del gateway web durante la carga")
    cli.add_argument("--segundos", type=int, default=20)
    cli.add_argument("--tasa", type=int, default=40, help="solicitudes por segundo")
    cli.add_argument("--cuenta", type=int, default=0, help="índice de la cuenta en cuentas.json")
    cli.add_argument("--conexiones-nuevas", action="store_true", help="una conexión TLS nueva por solicitud")
    args = cli.parse_args()
    if args.segundos < 1 or args.tasa < 1:
        cli.error("--segundos y --tasa deben ser positivos")
    for programa in ("kubectl", "k6"):
        if shutil.which(programa) is None:
            sys.exit(f"Falta {programa} en el PATH.")

    origen = origen_del_cluster()
    usuario, clave = leer_cuenta(args.cuenta)
    pods = escalar(args.replicas)
    nodos = {p["metadata"]["name"]: p["spec"].get("nodeName", "?") for p in pods}
    print(f"\nGateway web con {args.replicas} réplica(s) lista(s):")
    for nombre, nodo in sorted(nodos.items(), key=lambda x: x[1]):
        print(f"  {nombre}  en {nodo}")
    if args.replicas == 3 and len(set(nodos.values())) < 3:
        print("  Aviso: las 3 réplicas no están en 3 nodos distintos.")

    token = iniciar_sesion(origen, usuario, clave)
    marca = f"demo-ps1-{args.replicas}r-" + datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    desde = (datetime.now(timezone.utc) - timedelta(seconds=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"\nCarga: {args.tasa} solicitudes/s durante {args.segundos} s por {origen} (marca {marca})\n", flush=True)

    privado = Path(tempfile.mkdtemp(prefix="ig-demo-ps1-"))
    try:
        sesion = privado / "sesion.json"
        descriptor = os.open(sesion, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as archivo:
            json.dump({"token": token}, archivo)
        script = privado / "ps1.js"
        script.write_text(K6_SCRIPT, encoding="utf-8")
        entorno = {k: v for k, v in os.environ.items()
                   if not k.startswith("K6_") and k.lower() not in {"http_proxy", "https_proxy", "all_proxy"}}
        entorno.update(DEMO_WEB=origen, DEMO_RUN=marca, DEMO_SESION=str(sesion), DEMO_TASA=str(args.tasa),
                       DEMO_SEGUNDOS=str(args.segundos), DEMO_NUEVAS="1" if args.conexiones_nuevas else "0")
        try:
            codigo = subprocess.run(["k6", "run", "--no-usage-report", str(script)], env=entorno).returncode
        except KeyboardInterrupt:
            print(f"\nInterrumpido. El gateway quedó con {args.replicas} réplica(s). Para volver a 3:\n"
                  f"  kubectl -n {NS} scale deployment/{GATEWAY} --replicas=3")
            return 130
    finally:
        shutil.rmtree(privado, ignore_errors=True)

    # Las réplicas que hubo al final también cuentan, por si alguna cambió durante la carga.
    for p in pods_gateway():
        nodos.setdefault(p["metadata"]["name"], p["spec"].get("nodeName", "?"))
    conteo, fallidos = contar_por_replica(nodos, marca, desde)
    total = sum(conteo.values())
    print("\nSolicitudes atendidas por cada réplica (según la marca en su log):\n")
    print(f"  {'Réplica':<46} {'Nodo':<8} {'Solicitudes':>11} {'%':>6}")
    for nombre in sorted(conteo, key=lambda n: nodos[n]):
        parte = f"{conteo[nombre] / total:.0%}" if total else "—"
        print(f"  {nombre:<46} {nodos[nombre]:<8} {conteo[nombre]:>11} {parte:>6}")
    print(f"  {'Total':<46} {'':<8} {total:>11}")
    if fallidos:
        print(f"\nNo se pudo leer el log de: {', '.join(fallidos)}")
    if total == 0:
        print("\nNo apareció ninguna marca en los logs: revise que el gateway registre las solicitudes.")
    if codigo:
        print(f"\nk6 terminó con código {codigo}.")
    return codigo


if __name__ == "__main__":
    raise SystemExit(main())
