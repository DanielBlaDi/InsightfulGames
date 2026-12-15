#!/usr/bin/env python3
"""Demostración en vivo RS1 (Replication / hot spare): se cae una réplica del gateway web.

Se corre en PC-A, con kubectl apuntando al clúster:

    python3 rs1.py 3     # con el patrón: 3 réplicas atienden tráfico y se mata una
    python3 rs1.py 1     # sin el patrón: una sola réplica y se mata esa

Qué hace:
  1. Deja api-gateway-component en el número de réplicas pedido y espera a que estén listas en el Service.
  2. Un cliente consulta /api/health por el WAF 4 veces por segundo (no necesita sesión).
  3. A los 5 s borra una réplica a la fuerza (--grace-period=0 --force), como si el proceso se cayera.
  4. Cada segundo muestra cuántas respuestas fueron 200, cuántas fallaron y cuántas réplicas siguen listas.
  5. Cuando vuelve a haber el mismo número de réplicas listas espera 5 s más y muestra el resumen.
  6. Al final, y también si se interrumpe con Ctrl+C, devuelve el gateway a 3 réplicas.

Solo usa la biblioteca estándar de Python.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
import random
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

NS = os.environ.get("IG_NAMESPACE", "insightfulgames")
GATEWAY = "api-gateway-component"
SELECTOR = f"app.kubernetes.io/name={GATEWAY}"
ORIGEN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")
RUTA = "/api/health"
REPLICAS_FINALES = 3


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
            raise RuntimeError(f"el gateway no quedó con {replicas} réplica(s) lista(s) en 3 minutos")
        time.sleep(2)


class Prueba:
    """Cliente por la entrada pública y observador de las réplicas listas, en hilos."""

    def __init__(self, host, puerto, tasa):
        self.host, self.puerto, self.intervalo = host, puerto, 1 / tasa
        self.ctx = ssl.create_default_context()
        self.alto = threading.Event()
        self.lock = threading.Lock()
        self.resultados = []          # (instante de fin, estado o tipo de error)
        self.listos = None
        self.historial = []           # (instante, réplicas listas)

    def consultar(self):
        try:
            conexion = http.client.HTTPSConnection(self.host, self.puerto, timeout=3, context=self.ctx)
            try:
                conexion.request("GET", RUTA)
                r = conexion.getresponse()
                r.read()
                estado = r.status
            finally:
                conexion.close()
        except (OSError, http.client.HTTPException) as error:
            estado = type(error).__name__
        with self.lock:
            self.resultados.append((time.monotonic(), estado))

    def cliente(self):
        with ThreadPoolExecutor(max_workers=16) as hilos:
            siguiente = time.monotonic()
            while not self.alto.is_set():
                hilos.submit(self.consultar)
                siguiente += self.intervalo
                self.alto.wait(max(0, siguiente - time.monotonic()))

    def observador(self):
        while not self.alto.is_set():
            try:
                listos = endpoints_listos()
                self.listos = listos
                self.historial.append((time.monotonic(), len(listos)))
            except (RuntimeError, subprocess.TimeoutExpired, ValueError):
                pass
            self.alto.wait(0.5)

    def __enter__(self):
        self.hilos = [threading.Thread(target=self.cliente, daemon=True),
                      threading.Thread(target=self.observador, daemon=True)]
        for h in self.hilos:
            h.start()
        return self

    def __exit__(self, *_):
        self.alto.set()
        for h in self.hilos:
            h.join(timeout=10)

    def entre(self, desde, hasta):
        with self.lock:
            return [e for t, e in self.resultados if desde <= t < hasta]


def demostracion(args, host, puerto):
    pods = escalar(args.replicas)
    victima = random.choice(pods)
    nombre_victima = victima["metadata"]["name"]
    nodo_victima = victima["spec"].get("nodeName", "?")
    originales = {p["metadata"]["name"] for p in pods}
    print(f"\nGateway web con {args.replicas} réplica(s) lista(s):")
    for p in sorted(pods, key=lambda p: p["spec"].get("nodeName", "")):
        print(f"  {p['metadata']['name']}  en {p['spec'].get('nodeName', '?')}")
    print(f"\nCliente: GET {RUTA} {args.tasa} veces por segundo por https://{host}:{puerto}")
    print(f"A los {args.antes} s se borra a la fuerza {nombre_victima} ({nodo_victima}).\n")
    print(f"  {'t':>5}   {'200':>4}   {'fallidas':>8}   {'réplicas listas':>15}")

    inicio = time.monotonic()
    borrado = recuperado = None
    with Prueba(host, puerto, args.tasa) as prueba:
        segundo = 0
        while True:
            segundo += 1
            objetivo = inicio + segundo
            time.sleep(max(0, objetivo - time.monotonic()))
            # Las respuestas de cada segundo se cuentan al terminar ese segundo.
            estados = prueba.entre(objetivo - 1, objetivo)
            ok = sum(e == 200 for e in estados)
            fallidas = len(estados) - ok
            listos = "?" if prueba.listos is None else str(len(prueba.listos))
            nota = ""
            if fallidas:
                nota = "  <- " + ", ".join(sorted({str(e) for e in estados if e != 200}))
            print(f"  {segundo:>4}s   {ok:>4}   {fallidas:>8}   {listos:>15}{nota}", flush=True)

            if borrado is None and segundo >= args.antes:
                kubectl("delete", "pod", nombre_victima, "--grace-period=0", "--force", "--wait=false")
                borrado = time.monotonic()
                print(f"  ----- {nombre_victima} borrado a la fuerza -----", flush=True)
            elif borrado is not None and recuperado is None:
                actuales = prueba.listos or set()
                if (len(actuales) == args.replicas and nombre_victima not in actuales
                        and actuales - originales):
                    recuperado = time.monotonic()
                    print(f"  ----- {args.replicas} réplica(s) lista(s) otra vez "
                          f"a los {recuperado - borrado:.1f} s, sin intervención -----", flush=True)
            if recuperado is not None and time.monotonic() - recuperado >= args.despues:
                break
            if borrado is not None and recuperado is None and time.monotonic() - borrado > args.limite:
                print(f"  No volvieron {args.replicas} réplica(s) lista(s) en {args.limite} s.")
                break
        time.sleep(3.5)   # deja terminar las consultas en curso (timeout de 3 s)
        todas = prueba.entre(inicio, time.monotonic() + 1)
        desde_borrado = prueba.entre(borrado, time.monotonic() + 1) if borrado else []
        minimo = min((n for t, n in prueba.historial if borrado and t >= borrado), default=None)

    fallidas = [e for e in desde_borrado if e != 200]
    sustitutos = [p for p in pods_gateway() if p["metadata"]["name"] not in originales]
    print("\nResumen")
    print(f"  Consultas: {len(todas)} · respuestas 200: {sum(e == 200 for e in todas)} · "
          f"fallidas: {sum(e != 200 for e in todas)}")
    print(f"  Desde el borrado: {len(fallidas)} de {len(desde_borrado)} consultas fallaron"
          + (f" ({', '.join(sorted({str(e) for e in fallidas}))})" if fallidas else ""))
    if minimo is not None:
        print(f"  Mínimo de réplicas listas tras el borrado: {minimo}")
    if recuperado:
        print(f"  {args.replicas} réplica(s) lista(s) otra vez a los {recuperado - borrado:.1f} s del borrado")
    for p in sustitutos:
        print(f"  Réplica nueva: {p['metadata']['name']} en {p['spec'].get('nodeName', '?')}")
    return 0 if recuperado else 1


def main():
    cli = argparse.ArgumentParser(description="Demostración RS1: caída de una réplica del gateway web.")
    cli.add_argument("replicas", type=int, choices=(1, 3), help="réplicas del gateway web durante la prueba")
    cli.add_argument("--antes", type=int, default=5, help="segundos de tráfico antes del borrado")
    cli.add_argument("--despues", type=int, default=5, help="segundos de tráfico tras la recuperación")
    cli.add_argument("--tasa", type=int, default=4, help="consultas por segundo")
    cli.add_argument("--limite", type=int, default=120, help="segundos máximos de espera de la recuperación")
    args = cli.parse_args()
    if min(args.antes, args.tasa, args.limite) < 1 or args.despues < 0:
        cli.error("los tiempos y la tasa deben ser positivos")
    if shutil.which("kubectl") is None:
        sys.exit("Falta kubectl en el PATH.")
    if any(h["spec"]["scaleTargetRef"]["name"] == GATEWAY for h in kjson("get", "hpa")["items"]):
        sys.exit("Un HPA controla las réplicas del gateway; esta demostración no lo escala.")
    partes = urlsplit(origen_del_cluster())

    codigo = 1
    try:
        codigo = demostracion(args, partes.hostname, partes.port)
    except KeyboardInterrupt:
        print("\nInterrumpido.")
        codigo = 130
    except RuntimeError as error:
        print(f"\nError: {error}")
    finally:
        print(f"\nDevolviendo el gateway web a {REPLICAS_FINALES} réplicas...", flush=True)
        try:
            pods = escalar(REPLICAS_FINALES)
            print(f"Gateway web con {len(pods)} réplicas listas: "
                  + ", ".join(sorted(p["spec"].get("nodeName", "?") for p in pods)))
        except (RuntimeError, KeyboardInterrupt) as error:
            print(f"No se pudo confirmar ({error}). Use:\n"
                  f"  kubectl -n {NS} scale deployment/{GATEWAY} --replicas={REPLICAS_FINALES}")
            codigo = codigo or 1
    return codigo


if __name__ == "__main__":
    raise SystemExit(main())
