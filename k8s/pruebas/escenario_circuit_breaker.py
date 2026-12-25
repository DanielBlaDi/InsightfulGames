#!/usr/bin/env python3
"""Escenario de confiabilidad del Circuit Breaker en K3s, con y sin el patrón, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_circuit_breaker.py

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Comprueba el contexto, las imágenes y la configuración de los gateways y la política de Profile/Stats.
  3. Pide el usuario y la clave de una cuenta de prueba. El token queda en una carpeta temporal privada.
  4. Corre dos brazos con el mismo fallo: con el patrón (umbral del ConfigMap) y sin él
     (CB_FAILURE_THRESHOLD=0). Cada brazo tiene línea base, bloqueo de la entrada a Profile/Stats
     con su NetworkPolicy, falla y recuperación (k8s/pruebas/circuit_breaker.py).
  5. Siempre restaura la NetworkPolicy y el umbral, aunque algo falle o se interrumpa con Ctrl+C.
  6. Escribe out/circuit-breaker/<fecha>/informe-circuit-breaker.pdf con gráficas y resultados.

Corta Profile/Stats unos minutos: úselo cuando nadie más esté usando el clúster.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/circuit-breaker/<fecha>
"""

import argparse
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time

ROOT = Path(__file__).resolve().parents[2]
PRUEBAS = ROOT / "k8s" / "pruebas"
SESION = ROOT / "performance" / "load-balancer" / "session.py"
NS = "insightfulgames"
ORIGEN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")
IMAGEN_ANTERIOR = "b61c15f64927"   # imágenes anteriores al Circuit Breaker, al PGN y a la cuota compartida
GATEWAYS = {"api-gateway-component": "api-gateway-web-config", "api-gateway-mobile": "api-gateway-mobile-config"}
POLITICA = "profile-stats-component-ingress"
FASES = (("baseline", 5), ("fault", 24), ("recovery", 40))
BRAZOS = (("activo", None), ("desactivado", 0))   # None: el umbral del ConfigMap
ENTRADAS = (("web", "Web"), ("movil", "Móvil"))
CLAVES = ("CB_FAILURE_THRESHOLD", "CB_OPEN_SECONDS", "HTTP_CONNECT_TIMEOUT", "HTTP_TIMEOUT")
RAPIDA_S = 0.5
PAQUETES = ["matplotlib>=3.8"]


# ---------------------------------------------------------------- entorno de Python

def preparar_python(modulos, paquetes):
    """Si faltan módulos, crea un venv privado, los instala y vuelve a lanzar este script con él."""
    if all(importlib.util.find_spec(m) for m in modulos):
        return
    if os.environ.get("IG_PRUEBAS_VENV"):
        sys.exit(f"No se pudieron cargar {', '.join(modulos)} en {os.environ['IG_PRUEBAS_VENV']}.")
    venv = Path.home() / ".cache" / "insightfulgames-pruebas"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    try:
        if not python.exists():
            print(f"Preparando un entorno de Python en {venv} (solo la primera vez)...")
            subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        subprocess.run([str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *paquetes],
                       check=True)
    except subprocess.CalledProcessError:
        sys.exit("No se pudo preparar el entorno de Python. En Ubuntu instale python3-venv "
                 "(sudo apt install python3-venv) y vuelva a intentarlo.")
    hijo = subprocess.Popen([str(python), str(Path(__file__).resolve()), *sys.argv[1:]],
                            env={**os.environ, "IG_PRUEBAS_VENV": str(venv)})
    while True:
        try:
            sys.exit(hijo.wait())
        except KeyboardInterrupt:
            pass   # el proceso hijo restaura el clúster y termina solo


# ---------------------------------------------------------------- utilidades

def ahora():
    return datetime.now(timezone.utc)


def leer_fecha(texto):
    """ISO 8601 o RFC 3339 con Z y hasta nanosegundos."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$", texto.strip())
    if not m:
        raise ValueError(f"Fecha no reconocida: {texto}")
    zona = "+00:00" if m.group(3) in (None, "Z") else m.group(3)
    return datetime.fromisoformat(m.group(1) + (m.group(2) or "")[:7] + zona)


def rfc3339(fecha):
    return fecha.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Kube:
    def __init__(self, contexto):
        self.contexto = contexto

    def __call__(self, *args, check=True, timeout=120):
        r = subprocess.run(["kubectl", "--context", self.contexto, "-n", NS, *args],
                           text=True, capture_output=True, timeout=timeout)
        if check and r.returncode:
            raise RuntimeError(f"kubectl {' '.join(args[:2])}: {(r.stderr or r.stdout).strip()}")
        return r.stdout

    def json(self, *args):
        return json.loads(self(*args, "-o", "json"))


def contexto_activo():
    if shutil.which("kubectl") is None:
        sys.exit("Falta kubectl en el PATH.")
    r = subprocess.run(["kubectl", "config", "current-context"], text=True, capture_output=True)
    if r.returncode or not r.stdout.strip():
        sys.exit("kubectl no tiene un contexto activo. Indique uno con --contexto.")
    return r.stdout.strip()


def origen_del_cluster(k):
    datos = k.json("get", "configmap", "insightfulgames-acceso").get("data", {})
    for origen in datos.get("WS_ALLOWED_ORIGINS", "").split(","):
        if ORIGEN.fullmatch(origen.strip()):
            return origen.strip()
    sys.exit("WS_ALLOWED_ORIGINS no tiene un origen https://<pc>.<tailnet>.ts.net:30443.")


def crear_sesion(origen, destino, titulo):
    print(f"\n{titulo}: escriba el usuario y la clave de una cuenta de prueba existente.")
    subprocess.run([sys.executable, "-B", str(SESION), "--origin", origen, "--output", str(destino)], check=True)


def imagen_corta(ref):
    """registro/espacio/nombre@sha256:<64> -> nombre@sha256:<12>…"""
    nombre = ref.rsplit("/", 1)[-1]
    if "@sha256:" in nombre:
        base, digest = nombre.split("@sha256:", 1)
        return f"{base}@sha256:{digest[:12]}…"
    return nombre


def guardar(carpeta, meta):
    (carpeta / "metadatos.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- ensayo

def tiene_umbral_propio(k, gateway):
    pod = k.json("get", "deployment", gateway)["spec"]["template"]["spec"]
    return any(e.get("name") == "CB_FAILURE_THRESHOLD" for c in pod["containers"] for e in c.get("env", []))


def esperar_rollouts(k, gateways):
    for g in gateways:
        print(f"  Esperando el rollout de {g}...")
        k("rollout", "status", f"deployment/{g}", "--timeout=300s", timeout=330)


def fijar_umbral(k, umbral):
    if umbral is None:
        propios = [g for g in GATEWAYS if tiene_umbral_propio(k, g)]
        if propios:
            k("set", "env", *[f"deployment/{g}" for g in propios], "CB_FAILURE_THRESHOLD-")
            esperar_rollouts(k, propios)
    else:
        k("set", "env", *[f"deployment/{g}" for g in GATEWAYS], f"CB_FAILURE_THRESHOLD={umbral}")
        esperar_rollouts(k, GATEWAYS)


def esperar_listos(k, segundos=180):
    limite = time.monotonic() + segundos
    while True:
        estado = {}
        for g in GATEWAYS:
            d = k.json("get", "deployment", g)
            n = d["spec"].get("replicas", 1)
            estado[g] = (d["status"].get("readyReplicas", 0), d["status"].get("updatedReplicas", 0), n)
        if all(n > 0 and listas == n and nuevas == n for listas, nuevas, n in estado.values()):
            return {g: n for g, (_, _, n) in estado.items()}
        if time.monotonic() > limite:
            raise RuntimeError(f"Los gateways no quedaron listos: {estado}")
        time.sleep(3)


def pods_en_marcha(k):
    pods = {}
    for g in GATEWAYS:
        items = k.json("get", "pods", "-l", f"app.kubernetes.io/name={g}")["items"]
        pods[g] = sorted(p["metadata"]["name"] for p in items
                         if p["status"].get("phase") == "Running" and not p["metadata"].get("deletionTimestamp"))
    return pods


def capturar(origen, sesion, fase, rondas, salida):
    print(f"  Fase {fase}: {rondas} rondas de consultas por la entrada web y la móvil...")
    subprocess.run([sys.executable, "-B", str(PRUEBAS / "circuit_breaker.py"), "--origin", origen,
                    "--session", str(sesion), "--phase", fase, "--count", str(rondas), "--output", str(salida)],
                   check=True, stdout=subprocess.DEVNULL)


def restaurar_politica(k, entrada):
    k("patch", "networkpolicy", POLITICA, "--type=merge", "-p", json.dumps({"spec": {"ingress": entrada}}))


def transiciones(k, desde):
    lineas = []
    for g in GATEWAYS:
        salida = k("logs", "-l", f"app.kubernetes.io/name={g}", "--prefix", "--timestamps", "--tail=-1",
                   f"--since-time={rfc3339(desde)}", "--max-log-requests=10", check=False, timeout=120)
        lineas += [linea for linea in salida.splitlines() if "circuito profile:" in linea]
    return lineas


def correr_brazo(k, brazo, umbral, origen, sesion, entrada, carpeta, meta):
    print(f"\n== Brazo {brazo}: " + ("umbral del ConfigMap (con el patrón)" if umbral is None
                                      else "CB_FAILURE_THRESHOLD=0 (sin el patrón)"))
    fijar_umbral(k, umbral)
    info = meta["brazos"][brazo] = {"umbral": "ConfigMap" if umbral is None else str(umbral)}
    info["replicas"] = esperar_listos(k)
    time.sleep(10)   # los EndpointSlices dejan de listar los Pods anteriores
    info["pods"] = pods_en_marcha(k)
    info["inicio"] = ahora().isoformat()
    guardar(carpeta, meta)
    capturar(origen, sesion, "baseline", 5, carpeta / f"{brazo}-baseline.json")
    k("patch", "networkpolicy", POLITICA, "--type=merge", "-p", '{"spec":{"ingress":[]}}')
    info["corte"] = ahora().isoformat()
    guardar(carpeta, meta)
    print("  Entrada a Profile/Stats bloqueada. Esperando 8 s a que se aplique...")
    time.sleep(8)
    capturar(origen, sesion, "fault", 24, carpeta / f"{brazo}-fault.json")
    restaurar_politica(k, entrada)
    info["restaurado"] = ahora().isoformat()
    guardar(carpeta, meta)
    print("  Política restaurada.")
    capturar(origen, sesion, "recovery", 40, carpeta / f"{brazo}-recovery.json")
    info["fin"] = ahora().isoformat()
    lineas = transiciones(k, leer_fecha(info["inicio"]) - timedelta(seconds=5))
    (carpeta / f"{brazo}-registros.txt").write_text("\n".join(lineas) + "\n", encoding="utf-8")
    guardar(carpeta, meta)


def limpiar(k, entrada, meta):
    anterior = signal.signal(signal.SIGINT, signal.SIG_IGN)   # que un segundo Ctrl+C no corte la restauración
    problemas = []
    try:
        try:
            restaurar_politica(k, entrada)
        except Exception as error:
            problemas.append(f"NetworkPolicy sin restaurar ({error}). Use: "
                             "kubectl -n insightfulgames apply -f k8s/profile-stats/networkpolicy.yaml")
        try:
            propios = [g for g in GATEWAYS if tiene_umbral_propio(k, g)]
            if propios:
                print("\nDevolviendo el umbral del ConfigMap a los gateways...")
                k("set", "env", *[f"deployment/{g}" for g in propios], "CB_FAILURE_THRESHOLD-")
                esperar_rollouts(k, propios)
        except Exception as error:
            problemas.append(f"Umbral sin restaurar ({error}). Use: kubectl -n insightfulgames set env "
                             "deployment/api-gateway-component deployment/api-gateway-mobile CB_FAILURE_THRESHOLD-")
    finally:
        signal.signal(signal.SIGINT, anterior)
    meta["limpieza"] = problemas or ["NetworkPolicy y umbral del ConfigMap restaurados."]
    for problema in problemas:
        print("ATENCIÓN:", problema)


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    imagenes = {g: [c["image"] for c in k.json("get", "deployment", g)["spec"]["template"]["spec"]["containers"]]
                for g in GATEWAYS}
    if any(IMAGEN_ANTERIOR in i for lista in imagenes.values() for i in lista):
        sys.exit(f"Los gateways usan imágenes {IMAGEN_ANTERIOR}, anteriores al Circuit Breaker. "
                 "Actualícelas con docs/integration-release.md y vuelva a correr este script.")
    config = {g: {c: k.json("get", "configmap", cm).get("data", {}).get(c) for c in CLAVES}
              for g, cm in GATEWAYS.items()}
    if any(c["CB_FAILURE_THRESHOLD"] in (None, "0") for c in config.values()):
        sys.exit("El ConfigMap de algún gateway no activa el Circuit Breaker (CB_FAILURE_THRESHOLD).")
    politica = k.json("get", "networkpolicy", POLITICA)
    entrada = politica["spec"].get("ingress") or []
    if not entrada:
        sys.exit("La NetworkPolicy de Profile/Stats ya está vacía, quizá por una corrida interrumpida. Restáurela con: "
                 "kubectl -n insightfulgames apply -f k8s/profile-stats/networkpolicy.yaml")

    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    for g, lista in imagenes.items():
        print(f"{g}: {', '.join(lista)}")
    print("\nEl ensayo bloquea Profile/Stats dos veces (unos 2 minutos cada una) y reinicia los gateways.")
    if not args.si and input("¿Continuar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
        sys.exit("Cancelado.")

    carpeta = ROOT / "out" / "circuit-breaker" / ahora().strftime("%Y%m%dT%H%M%SZ")
    carpeta.mkdir(parents=True)
    (carpeta / "politica-original.json").write_text(json.dumps(politica, indent=2), encoding="utf-8")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes,
            "configuracion": config, "brazos": {}}
    guardar(carpeta, meta)
    privado = Path(tempfile.mkdtemp(prefix="ig-cb-"))
    codigo = 0
    try:
        sesion = privado / "sesion.json"
        crear_sesion(origen, sesion, "Cuenta de prueba")
        for brazo, umbral in BRAZOS:
            correr_brazo(k, brazo, umbral, origen, sesion, entrada, carpeta, meta)
    except KeyboardInterrupt:
        meta["error"] = "Ensayo interrumpido con Ctrl+C."
        codigo = 130
    except Exception as error:
        meta["error"] = f"El ensayo se detuvo: {str(error).rstrip('.')}."
        codigo = 1
    finally:
        limpiar(k, entrada, meta)
        shutil.rmtree(privado, ignore_errors=True)
        meta["fin"] = ahora().isoformat()
        guardar(carpeta, meta)
    if meta.get("error"):
        print("\n" + meta["error"])
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def cargar(ruta):
    return json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else None


def muestras(fase, entrada, ruta):
    """(hora absoluta de inicio, latencia en s, estado HTTP) de una ruta en una fase."""
    if not fase:
        return []
    t0 = leer_fecha(fase["utc"])
    return [(t0 + timedelta(seconds=m["start_s"]), m["elapsed_s"], m["status"])
            for m in fase["muestras"].get(entrada, []) if m["path"] == ruta]


def percentil(valores, p):
    if not valores:
        return None
    orden = sorted(valores)
    return orden[min(len(orden) - 1, round(p / 100 * (len(orden) - 1)))]


def resumir(meta, datos):
    res = {}
    for brazo, _ in BRAZOS:
        info = meta["brazos"].get(brazo, {})
        restaurado = leer_fecha(info["restaurado"]) if info.get("restaurado") else None
        for entrada, _ in ENTRADAS:
            falla = muestras(datos[brazo]["fault"], entrada, "/profile/me")
            logica = muestras(datos[brazo]["fault"], entrada, "/games?limit=1")
            recuperacion = muestras(datos[brazo]["recovery"], entrada, "/profile/me")
            segunda = falla[len(falla) // 2:]
            primero = next((t + timedelta(seconds=e) for t, e, s in recuperacion if s == 200), None)
            res[brazo, entrada] = {
                "n": len(falla),
                "c200": sum(s == 200 for _, _, s in falla),
                "c503": sum(s == 503 for _, _, s in falla),
                "rapidas": sum(s == 503 and e < RAPIDA_S for _, e, s in falla),
                "n2": len(segunda),
                "rapidas2": sum(s == 503 and e < RAPIDA_S for _, e, s in segunda),
                "c200_2": sum(s == 200 for _, _, s in segunda),
                "espera": sum(e for _, e, _ in falla),
                "mediana": percentil([e for _, e, _ in falla], 50),
                "p95": percentil([e for _, e, _ in falla], 95),
                "gl_ok": sum(s == 200 for _, _, s in logica),
                "gl_n": len(logica),
                "recuperacion": (primero - restaurado).total_seconds() if primero and restaurado else None,
            }
    return res


def criterios(res, meta, carpeta):
    def todos(brazos, prueba):
        valores = [res[b, e] for b in brazos for e, _ in ENTRADAS]
        if any(v["n"] == 0 for v in valores):
            return "Sin datos"
        return "Cumple" if all(prueba(v) for v in valores) else "No cumple"

    def detalle(brazos, texto):
        return " · ".join(f"{'con' if b == 'activo' else 'sin'} patrón, {nombre.lower()}: {texto(res[b, e])}"
                          for b in brazos for e, nombre in ENTRADAS)

    pct = lambda a, b: f"{a} de {b}" if b else "—"
    ambos = ("activo", "desactivado")

    # Registros del gateway: qué réplicas abrieron el circuito con el patrón y si hubo transiciones sin él.
    pods = meta.get("brazos", {}).get("activo", {}).get("pods", {})
    abiertas = {pod for pod, cambios in leer_transiciones(carpeta / "activo-registros.txt").items()
                if any(nuevo == "open" for _, _, nuevo in cambios)}
    por_gateway = {g: (sum(p.startswith(g + "-") for p in abiertas), len(pods.get(g, [])) or "?") for g in GATEWAYS}
    if not (carpeta / "activo-registros.txt").exists():
        aperturas = "Sin datos"
    else:
        aperturas = "Cumple" if all(n >= 1 for n, _ in por_gateway.values()) else "No cumple"
    sin_patron = leer_transiciones(carpeta / "desactivado-registros.txt")
    rapidas_sin = todos(("desactivado",), lambda v: v["rapidas"] == 0)
    if rapidas_sin == "Cumple" and sin_patron:
        rapidas_sin = "No cumple"
    return [
        ("El bloqueo funcionó: Profile/Stats no respondió 200 en la segunda mitad de la falla (validez del ensayo)",
         todos(ambos, lambda v: v["n2"] > 0 and v["c200_2"] == 0),
         detalle(ambos, lambda v: f"{v['c200_2']} respuestas 200")),
        ("Con el patrón, las réplicas abrieron su circuito tras sus propios fallos (registros «closed -> open»)",
         aperturas,
         f"web: {por_gateway['api-gateway-component'][0]} de {por_gateway['api-gateway-component'][1]} réplicas · "
         f"móvil: {por_gateway['api-gateway-mobile'][0]} de {por_gateway['api-gateway-mobile'][1]}"),
        ("Con el patrón y el circuito abierto, el gateway respondió 503 en menos de 500 ms, sin esperar al servicio",
         todos(("activo",), lambda v: v["rapidas"] > 0),
         detalle(("activo",), lambda v: f"{pct(v['rapidas'], v['n'])} al instante")),
        ("Sin el patrón, cada consulta esperó al servicio caído: ninguna bajó de 500 ms y el circuito no cambió",
         rapidas_sin,
         detalle(("desactivado",), lambda v: f"{v['rapidas']} rápidas de {v['n']}")
         + f" · transiciones registradas: {sum(len(c) for c in sin_patron.values())}"),
        ("Game Logic siguió respondiendo 200 durante la falla",
         todos(ambos, lambda v: v["gl_n"] > 0 and v["gl_ok"] == v["gl_n"]),
         detalle(ambos, lambda v: pct(v["gl_ok"], v["gl_n"]))),
        ("Profile/Stats volvió a responder 200 sin intervención después de restaurar la política",
         todos(ambos, lambda v: v["recuperacion"] is not None),
         detalle(ambos, lambda v: "—" if v["recuperacion"] is None else f"{v['recuperacion']:.1f} s")),
    ]


PATRON_LOG = re.compile(r"^\[pod/([^/\]]+)/[^\]]*\]\s+(\S+)\s.*circuito profile: (\w+) -> (\w+)")


def leer_transiciones(ruta):
    por_pod = {}
    if ruta.exists():
        for linea in ruta.read_text(encoding="utf-8").splitlines():
            m = PATRON_LOG.match(linea)
            if m:
                try:
                    por_pod.setdefault(m.group(1), []).append((leer_fecha(m.group(2)), m.group(3), m.group(4)))
                except ValueError:
                    continue
    return {pod: sorted(lista) for pod, lista in por_pod.items()}


# ---------------------------------------------------------------- PDF

TINTA, SUAVE, FONDO, BORDE = "#1F1B16", "#6B6255", "#F8F5EC", "#D9D2BF"
AZUL, NARANJA, GRIS = "#0072B2", "#E69F00", "#8C8C8C"
VERDE, ROJO, AMBAR = "#2E7D32", "#C62828", "#F9A825"
COLOR_RESULTADO = {"Cumple": "#DCEFD9", "No cumple": "#F6D5D2", "Sin datos": "#ECE9E2"}


class Pdf:
    W, H, M = 8.27, 11.69, 0.75

    def __init__(self, ruta, pie):
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import pyplot
        from matplotlib.backends.backend_pdf import PdfPages
        from matplotlib.patches import Rectangle
        self.plt, self.Rectangle = pyplot, Rectangle
        self.pdf, self.pie, self.pagina = PdfPages(ruta), pie, 0
        self.nueva()

    def nueva(self):
        self.pagina += 1
        self.fig = self.plt.figure(figsize=(self.W, self.H))
        self.fig.text(self.M / self.W, 0.4 / self.H, self.pie, size=7, color=SUAVE)
        self.fig.text(1 - self.M / self.W, 0.4 / self.H, f"Página {self.pagina}", size=7, color=SUAVE, ha="right")
        self.y = self.H - self.M

    def salto(self):
        self.pdf.savefig(self.fig)
        self.plt.close(self.fig)
        self.nueva()

    def cabe(self, alto):
        if self.y - alto < self.M + 0.3:
            self.salto()

    @staticmethod
    def partir(texto, ancho_in, size, factor=0.54):
        lineas = []
        for parrafo in str(texto).split("\n"):
            lineas += textwrap.wrap(parrafo, max(4, int(ancho_in / (size / 72 * factor)))) or [""]
        return lineas

    def texto(self, texto, size=9.5, peso="normal", color=TINTA, antes=0.0, despues=0.08):
        alto_linea = size * 1.4 / 72
        lineas = self.partir(texto, self.W - 2 * self.M, size, 0.58 if peso == "bold" else 0.54)
        self.cabe(antes + alto_linea * len(lineas))
        self.y -= antes
        for linea in lineas:
            self.y -= alto_linea
            self.fig.text(self.M / self.W, self.y / self.H, linea, size=size, weight=peso, color=color)
        self.y -= despues

    def titulo(self, texto):
        self.texto(texto, size=12.5, peso="bold", antes=0.12, despues=0.06)

    def bloque(self, titulo, alto, descripcion=None):
        """Título y descripción que no se separan del bloque de `alto` pulgadas que los sigue."""
        cabecera = 0.18 + 12.5 * 1.4 / 72
        if descripcion:
            cabecera += len(self.partir(descripcion, self.W - 2 * self.M, 8.5)) * 8.5 * 1.4 / 72 + 0.08
        self.cabe(cabecera + min(alto, self.H - 2 * self.M - 1.5 - cabecera))
        self.titulo(titulo)
        if descripcion:
            self.texto(descripcion, size=8.5, color=SUAVE)

    def alto_tabla(self, filas, anchos, size=8):
        util = self.W - 2 * self.M
        alto_linea, pad = size * 1.35 / 72, 0.05
        return sum(max(len(self.partir(c, a * util - 2 * pad, size, 0.58 if i == 0 else 0.54))
                       for c, a in zip(fila, anchos)) * alto_linea + 2 * pad for i, fila in enumerate(filas)) + 0.14

    def tabla(self, filas, anchos, size=8, fondos=None):
        """filas[0] es el encabezado. anchos: fracciones del ancho útil. fondos: {(fila, columna): color}."""
        util = self.W - 2 * self.M
        anchos = [a * util for a in anchos]
        alto_linea, pad = size * 1.35 / 72, 0.05
        preparadas = []
        for i, fila in enumerate(filas):
            celdas = [self.partir(c, w - 2 * pad, size, 0.58 if i == 0 else 0.54) for c, w in zip(fila, anchos)]
            preparadas.append((celdas, max(len(c) for c in celdas) * alto_linea + 2 * pad))
        total = sum(alto for _, alto in preparadas)
        if total < self.H - 2 * self.M - 1.5:   # una tabla que cabe en una página no se parte
            self.cabe(total)
        for i, (celdas, alto) in enumerate(preparadas):
            self.cabe(alto)
            x = self.M
            for j, (lineas, w) in enumerate(zip(celdas, anchos)):
                fondo = TINTA if i == 0 else (fondos or {}).get((i, j), FONDO if i % 2 == 0 else "white")
                self.fig.patches.append(self.Rectangle(
                    (x / self.W, (self.y - alto) / self.H), w / self.W, alto / self.H,
                    transform=self.fig.transFigure, facecolor=fondo, edgecolor=BORDE, linewidth=0.5))
                for n, linea in enumerate(lineas):
                    base = self.y - pad - (n + 1) * alto_linea + 0.25 * alto_linea
                    self.fig.text((x + pad) / self.W, base / self.H, linea, size=size,
                                  color="white" if i == 0 else TINTA, weight="bold" if i == 0 else "normal")
                x += w
            self.y -= alto
        self.y -= 0.14

    def ejes(self, alto, filas=1, separacion=0.55, izquierda=0.8, abajo=0.5, arriba=0.3):
        self.cabe(alto)
        util = (alto - abajo - arriba - separacion * (filas - 1)) / filas
        lista = []
        for n in range(filas):
            y0 = self.y - arriba - (n + 1) * util - n * separacion
            lista.append(self.fig.add_axes([(self.M + izquierda) / self.W, y0 / self.H,
                                            (self.W - 2 * self.M - izquierda - 0.1) / self.W, util / self.H]))
        self.y -= alto
        return lista

    def cerrar(self):
        self.pdf.savefig(self.fig)
        self.plt.close(self.fig)
        self.pdf.close()


def estilo(ax):
    for lado in ("top", "right"):
        ax.spines[lado].set_visible(False)
    for lado in ("left", "bottom"):
        ax.spines[lado].set_color(BORDE)
    ax.tick_params(labelsize=7.5, colors=SUAVE)
    ax.grid(axis="y", color="#EEEAE0", linewidth=0.6)
    ax.set_axisbelow(True)


def marcas_eje(ax):
    """Marcas legibles en un eje logarítmico de segundos: 20 ms, 100 ms, 0,5 s, 3 s…"""
    from matplotlib.ticker import NullLocator
    bajo, alto = ax.get_ylim()
    marcas = [m for m in (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 3, 5, 10, 15, 20) if bajo <= m <= alto]
    ax.set_yticks(marcas, [f"{m * 1000:.0f} ms" if m < 1 else f"{m:g} s" for m in marcas])
    ax.yaxis.set_minor_locator(NullLocator())


def ms(valor):
    return "—" if valor is None else f"{valor * 1000:.0f} ms"


def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = json.loads((carpeta / "metadatos.json").read_text(encoding="utf-8"))
    datos = {b: {f: cargar(carpeta / f"{b}-{f}.json") for f, _ in FASES} for b, _ in BRAZOS}
    res = resumir(meta, datos)
    ruta = carpeta / "informe-circuit-breaker.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Circuit Breaker en K3s · {fecha} UTC")

    pdf.texto("Escenario de confiabilidad: Circuit Breaker", size=17, peso="bold", despues=0.04)
    pdf.texto("InsightfulGames · Prototipo 4 · ensayo en el clúster K3s, con y sin el patrón", size=10.5,
              color=SUAVE, despues=0.18)
    config = meta.get("configuracion", {}).get("api-gateway-component", {})
    replicas = next((b.get("replicas") for b in meta.get("brazos", {}).values() if b.get("replicas")), {})
    pdf.tabla([
        ["Dato", "Valor"],
        ["Fecha (UTC)", f"{fecha} a {meta.get('fin', '')[11:19]}"],
        ["Contexto de kubectl", meta.get("contexto", "")],
        ["Entrada probada", f"{meta.get('origen', '')} (web) y puerto 30444 (móvil), a través del WAF"],
        ["Imágenes de los gateways", "\n".join(imagen_corta(i) for lista in meta.get("imagenes", {}).values()
                                               for i in lista)],
        ["Configuración (ConfigMap)", f"CB_FAILURE_THRESHOLD={config.get('CB_FAILURE_THRESHOLD')} · "
                                      f"CB_OPEN_SECONDS={config.get('CB_OPEN_SECONDS')} s\n"
                                      f"HTTP_CONNECT_TIMEOUT={config.get('HTTP_CONNECT_TIMEOUT')} s · "
                                      f"HTTP_TIMEOUT={config.get('HTTP_TIMEOUT')} s"],
        ["Réplicas listas", f"gateway web: {replicas.get('api-gateway-component', '—')} · "
                            f"gateway móvil: {replicas.get('api-gateway-mobile', '—')}"],
    ], [0.27, 0.73])
    if meta.get("error"):
        pdf.texto(meta["error"] + " Los resultados que siguen son parciales.", size=9.5, peso="bold", color=ROJO)

    escenario = [
        ["Elemento", "En este ensayo"],
        ["Fuente", "Falla interna: Profile/Stats deja de recibir conexiones."],
        ["Estímulo", "Se vacía la NetworkPolicy de entrada de Profile/Stats mientras un cliente web y uno móvil "
                     "consultan /profile/me (Profile/Stats) y /games (Game Logic) cada 0,5 s, a través del WAF."],
        ["Artefacto", "Conector HTTP de los gateways web (3 réplicas) y móvil (1). Sin el patrón: "
                      "CB_FAILURE_THRESHOLD=0. Con el patrón: el umbral del ConfigMap (5 fallos seguidos)."],
        ["Entorno", "K3s en operación con un servicio caído; el resto del sistema funciona."],
        ["Respuesta", "Con el circuito abierto, el gateway responde 503 sin llamar a Profile/Stats; Game Logic sigue "
                      "respondiendo. A los CB_OPEN_SECONDS prueba una llamada y, al restaurar la política, se cierra solo."],
        ["Medida", "Latencia de las respuestas durante la falla (criterio: menos de 500 ms con el circuito abierto), "
                   "respuestas 200 de Game Logic y tiempo hasta el primer 200 de Profile/Stats tras restaurar."],
    ]
    pdf.bloque("Escenario", pdf.alto_tabla(escenario, [0.18, 0.82]))
    pdf.tabla(escenario, [0.18, 0.82])

    lista = criterios(res, meta, carpeta)
    filas = [["Criterio", "Resultado", "Detalle"]] + [list(c) for c in lista]
    pdf.bloque("Resultado", pdf.alto_tabla(filas, [0.44, 0.13, 0.43]))
    pdf.tabla(filas, [0.44, 0.13, 0.43], fondos={(i + 1, 1): COLOR_RESULTADO[c[1]] for i, c in enumerate(lista)})
    pdf.texto("Una respuesta «rápida» es un 503 en menos de 500 ms: el gateway no esperó al servicio. "
              "Con el circuito desactivado, cada consulta espera el plazo de conexión (HTTP_CONNECT_TIMEOUT).",
              size=8, color=SUAVE)

    pdf.bloque("Latencia de Profile/Stats durante el ensayo", 5.9,
               "Cada punto es una consulta a /profile/me. Relleno: 200; hueco: error (503). La franja roja es el "
               "bloqueo, desde que se vacía la política hasta que se restaura. Escala logarítmica.")
    ejes = pdf.ejes(5.9, filas=2, arriba=0.55, separacion=0.6)
    for ax, (brazo, _) in zip(ejes, BRAZOS):
        estilo(ax)
        info = meta.get("brazos", {}).get(brazo, {})
        nombre = "Con el patrón (umbral del ConfigMap)" if brazo == "activo" else "Sin el patrón (umbral 0)"
        ax.set_title(nombre, size=9.5, loc="left", color=TINTA, weight="bold")
        if not info.get("corte"):
            ax.text(0.5, 0.5, "Sin datos de este brazo", ha="center", va="center", transform=ax.transAxes,
                    color=SUAVE)
            continue
        corte = leer_fecha(info["corte"])
        fin_corte = (leer_fecha(info["restaurado"]) - corte).total_seconds() if info.get("restaurado") else None
        for entrada, etiqueta in ENTRADAS:
            color, marca = (AZUL, "o") if entrada == "web" else (NARANJA, "^")
            puntos = [((t - corte).total_seconds(), e, s) for f, _ in FASES
                      for t, e, s in muestras(datos[brazo][f], entrada, "/profile/me")]
            buenos = [(x, e) for x, e, s in puntos if s == 200]
            malos = [(x, e) for x, e, s in puntos if s != 200]
            ax.scatter([x for x, _ in buenos], [e for _, e in buenos], s=13, color=color, marker=marca,
                       label=f"{etiqueta} · 200", zorder=3)
            ax.scatter([x for x, _ in malos], [e for _, e in malos], s=15, facecolors="none", edgecolors=color,
                       marker=marca, linewidths=0.9, label=f"{etiqueta} · error", zorder=3)
        if fin_corte is not None:
            ax.axvspan(0, fin_corte, color=ROJO, alpha=0.07, lw=0)
        ax.axhline(RAPIDA_S, color=SUAVE, linestyle="--", linewidth=0.8)
        ax.set_yscale("log")
        marcas_eje(ax)
        ax.set_ylabel("Latencia", size=8, color=SUAVE)
        ax.text(1.0, RAPIDA_S, " 500 ms", transform=ax.get_yaxis_transform(), size=7, color=SUAVE, va="bottom",
                ha="right")
    ejes[-1].set_xlabel("Segundos desde el bloqueo de Profile/Stats", size=8, color=SUAVE)
    ejes[0].legend(fontsize=7, ncol=4, frameon=False, loc="lower left", bbox_to_anchor=(0, 1.12))

    filas = [["Brazo", "Entrada", "Consultas en la falla", "503 rápidas (< 500 ms)", "Mediana", "p95",
              "Game Logic 200", "Primer 200 tras restaurar"]]
    for brazo, _ in BRAZOS:
        for entrada, etiqueta in ENTRADAS:
            v = res[brazo, entrada]
            filas.append(["Con el patrón" if brazo == "activo" else "Sin el patrón", etiqueta, str(v["n"]),
                          f"{v['rapidas']} de {v['n']}", ms(v["mediana"]), ms(v["p95"]),
                          f"{v['gl_ok']} de {v['gl_n']}",
                          "—" if v["recuperacion"] is None else f"{v['recuperacion']:.1f} s"])
    anchos = [0.15, 0.09, 0.12, 0.14, 0.11, 0.11, 0.13, 0.15]
    pdf.bloque("Mediciones por brazo y entrada", pdf.alto_tabla(filas, anchos, size=7.8))
    pdf.tabla(filas, anchos, size=7.8)

    pdf.bloque("Consultas a Profile/Stats durante la falla", 2.7,
               "Cuántas respondió el gateway al instante (503 en menos de 500 ms, con el circuito abierto) y cuántas "
               "esperaron al servicio caído. A la derecha, el tiempo total que esperó el cliente.")
    ax = pdf.ejes(2.7, izquierda=1.45, abajo=0.45, arriba=0.4)[0]
    estilo(ax)
    ax.grid(axis="x", color="#EEEAE0", linewidth=0.6)
    ax.grid(axis="y", visible=False)
    filas_grafica = [(e, b) for e, _ in ENTRADAS for b, _ in BRAZOS]
    tope = max([res[b, e]["n"] for e, b in filas_grafica] + [1])
    for fila, (entrada, brazo) in enumerate(filas_grafica):
        v = res[brazo, entrada]
        ax.barh(fila, v["rapidas"], color=AZUL, height=0.62)
        ax.barh(fila, v["n"] - v["rapidas"], left=v["rapidas"], color=GRIS, height=0.62)
        ax.text(v["n"] + tope * 0.02, fila, f"{v['espera']:.0f} s de espera", va="center", size=7.5, color=TINTA)
    ax.set_yticks(range(len(filas_grafica)),
                  [f"{dict(ENTRADAS)[e]} · {'con' if b == 'activo' else 'sin'} patrón" for e, b in filas_grafica],
                  size=8)
    ax.invert_yaxis()
    ax.set_xlim(0, tope * 1.35)
    ax.set_xlabel("Consultas", size=8, color=SUAVE)
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color=AZUL, label="al instante (< 500 ms)"),
                       Patch(color=GRIS, label="esperó al servicio")], fontsize=7, ncol=2, frameon=False,
              loc="lower left", bbox_to_anchor=(0, 1.0))

    info = meta.get("brazos", {}).get("activo", {})
    por_pod = leer_transiciones(carpeta / "activo-registros.txt")
    alto = max(1.6, 0.42 * len(por_pod) + 1.0)
    pdf.bloque("Estado del circuito de Profile/Stats en cada réplica, con el patrón", alto,
               "Según los registros de los gateways («circuito profile: …»). Solo aparecen las réplicas que "
               "cambiaron de estado. Las horas son las del clúster; las líneas negras marcan el bloqueo y la "
               "restauración.")
    ax = pdf.ejes(alto, izquierda=1.3, abajo=0.45)[0]
    estilo(ax)
    ax.grid(False)
    if not por_pod or not info.get("corte"):
        ax.text(0.5, 0.5, "No se encontraron transiciones del circuito en los registros", ha="center",
                va="center", transform=ax.transAxes, color=SUAVE, size=8.5)
        ax.set_yticks([])
    else:
        corte = leer_fecha(info["corte"])
        inicio = (leer_fecha(info["inicio"]) - corte).total_seconds()
        final = (leer_fecha(info.get("fin") or info["restaurado"]) - corte).total_seconds()
        colores = {"closed": VERDE, "open": ROJO, "half_open": AMBAR}
        nombres = []
        for fila, (pod, cambios) in enumerate(sorted(por_pod.items())):
            tipo = "web" if pod.startswith("api-gateway-component") else "móvil"
            nombres.append(f"{tipo} · {pod.rsplit('-', 1)[-1]}")
            estado, desde = cambios[0][1], inicio
            for hora, _, nuevo in cambios:
                x = (hora - corte).total_seconds()
                ax.broken_barh([(desde, max(0.05, x - desde))], (fila - 0.32, 0.64), color=colores.get(estado, GRIS))
                estado, desde = nuevo, x
            ax.broken_barh([(desde, max(0.05, final - desde))], (fila - 0.32, 0.64), color=colores.get(estado, GRIS))
        ax.set_yticks(range(len(nombres)), nombres, size=7.5)
        ax.set_ylim(-0.6, len(nombres) - 0.4)
        ax.invert_yaxis()
        for x in (0, (leer_fecha(info["restaurado"]) - corte).total_seconds() if info.get("restaurado") else None):
            if x is not None:
                ax.axvline(x, color=TINTA, linewidth=0.8)
        ax.legend(handles=[Patch(color=VERDE, label="cerrado"), Patch(color=ROJO, label="abierto"),
                           Patch(color=AMBAR, label="semiabierto")], fontsize=7, ncol=3, frameon=False,
                  loc="lower left", bbox_to_anchor=(0, 1.0))
    ax.set_xlabel("Segundos desde el bloqueo de Profile/Stats", size=8, color=SUAVE)

    pdf.titulo("Notas del ensayo")
    pdf.texto("• Cada brazo usa la misma cuenta, el mismo origen, las mismas fases y el mismo método de fallo: "
              f"línea base de {FASES[0][1]} rondas, falla de {FASES[1][1]} y recuperación de hasta {FASES[2][1]}.",
              size=8.5)
    pdf.texto("• El estado del circuito es por proceso: cada réplica del gateway web abre el suyo tras sus propios "
              "fallos, así que las réplicas pueden abrir y cerrar en momentos distintos.", size=8.5)
    pdf.texto("• Si el bloqueo no se aplicó (criterio de validez), el ensayo se descarta: K3s pudo mantener abierta "
              "una conexión existente.", size=8.5)
    for nota in meta.get("limpieza", []):
        pdf.texto(f"• Al terminar: {nota}", size=8.5)
    pdf.texto(f"Datos crudos: {carpeta.relative_to(ROOT) if carpeta.is_relative_to(ROOT) else carpeta}", size=8,
              color=SUAVE, antes=0.06)
    pdf.cerrar()
    return ruta


# ---------------------------------------------------------------- entrada

def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--contexto", help="Contexto de kubectl. Por defecto, el activo.")
    cli.add_argument("--si", action="store_true", help="No pedir confirmación antes de cortar Profile/Stats.")
    cli.add_argument("--solo-informe", type=Path, metavar="CARPETA", help="Rehacer el PDF de una corrida anterior.")
    args = cli.parse_args()
    preparar_python(["matplotlib"], PAQUETES)
    if args.solo_informe:
        print("Informe:", informe(args.solo_informe))
        return 0
    return ensayo(args)


if __name__ == "__main__":
    raise SystemExit(main())
