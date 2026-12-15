"""Piezas comunes de los escenarios de calidad (k8s/pruebas/escenario_*.py).

Entorno de Python, acceso al clúster con kubectl, sesiones de prueba, peticiones HTTPS a la entrada pública,
ejecución protegida (limpieza aunque falle o se interrumpa) y el PDF de resultados. No se ejecuta solo.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import datetime, timezone
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import textwrap
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
PRUEBAS = ROOT / "k8s" / "pruebas"
SESION = ROOT / "performance" / "load-balancer" / "session.py"
NS = "insightfulgames"
ORIGEN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")
# Imágenes construidas el 13 de diciembre a las 03:00, antes de throttling, descubrimiento de Game Logic,
# Circuit Breaker, PGN y la cuota compartida.
IMAGEN_ANTERIOR = "b61c15f64927"
PUERTO_MOVIL = 30444
PUERTO_HTTP = 30080


# ---------------------------------------------------------------- entorno de Python

def preparar_python(modulos, paquetes):
    """Si faltan módulos, crea un venv privado, los instala y vuelve a lanzar el script con él."""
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
    hijo = subprocess.Popen([str(python), str(Path(sys.argv[0]).resolve()), *sys.argv[1:]],
                            env={**os.environ, "IG_PRUEBAS_VENV": str(venv)})
    while True:
        try:
            sys.exit(hijo.wait())
        except KeyboardInterrupt:
            pass   # el proceso hijo restaura el clúster y termina solo


def principal(doc, ensayo, informe, modulos=("matplotlib",), paquetes=("matplotlib>=3.8",), opciones=None):
    """Línea de órdenes común: --contexto, --si, --solo-informe y las opciones propias del escenario."""
    cli = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--contexto", help="Contexto de kubectl. Por defecto, el activo.")
    cli.add_argument("--si", action="store_true", help="No pedir confirmación antes de empezar.")
    cli.add_argument("--solo-informe", type=Path, metavar="CARPETA", help="Rehacer el PDF de una corrida anterior.")
    if opciones:
        opciones(cli)
    args = cli.parse_args()
    preparar_python(list(modulos), list(paquetes))
    if args.solo_informe:
        print("Informe:", informe(args.solo_informe))
        return 0
    return ensayo(args)


# ---------------------------------------------------------------- utilidades

def ahora():
    return datetime.now(timezone.utc)


def leer_fecha(texto):
    """ISO 8601 o RFC 3339 con Z y hasta nanosegundos."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)?$", str(texto).strip())
    if not m:
        raise ValueError(f"Fecha no reconocida: {texto}")
    zona = "+00:00" if m.group(3) in (None, "Z") else m.group(3)
    return datetime.fromisoformat(m.group(1) + (m.group(2) or "")[:7] + zona)


def rfc3339(fecha):
    return fecha.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def percentil(valores, p):
    if not valores:
        return None
    orden = sorted(valores)
    return orden[min(len(orden) - 1, round(p / 100 * (len(orden) - 1)))]


def cargar(ruta):
    ruta = Path(ruta)
    return json.loads(ruta.read_text(encoding="utf-8")) if ruta.exists() else None


def guardar(carpeta, meta, nombre="metadatos.json"):
    (Path(carpeta) / nombre).write_text(json.dumps(meta, indent=2, ensure_ascii=False, default=str),
                                        encoding="utf-8")


def nueva_carpeta(nombre):
    carpeta = ROOT / "out" / nombre / ahora().strftime("%Y%m%dT%H%M%SZ")
    carpeta.mkdir(parents=True)
    return carpeta


def confirmar(args, texto):
    print("\n" + texto)
    if not args.si and input("¿Continuar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
        sys.exit("Cancelado.")


def ruta_legible(carpeta):
    carpeta = Path(carpeta).resolve()
    return carpeta.relative_to(ROOT) if carpeta.is_relative_to(ROOT) else carpeta


# ---------------------------------------------------------------- clúster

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


def host_de(origen):
    return urlsplit(origen).hostname


def imagen_corta(ref):
    """registro/espacio/nombre@sha256:<64> -> nombre@sha256:<12>…"""
    nombre = ref.rsplit("/", 1)[-1]
    if "@sha256:" in nombre:
        base, digest = nombre.split("@sha256:", 1)
        return f"{base}@sha256:{digest[:12]}…"
    return nombre


def imagenes_de(k, despliegues):
    return {d: [c["image"] for c in k.json("get", "deployment", d)["spec"]["template"]["spec"]["containers"]]
            for d in despliegues}


def exigir_imagenes_nuevas(imagenes, requieren, motivo):
    viejas = [d for d in requieren if any(IMAGEN_ANTERIOR in i for i in imagenes.get(d, []))]
    if viejas:
        sys.exit(f"{', '.join(viejas)} usa(n) imágenes {IMAGEN_ANTERIOR}, anteriores a {motivo}. "
                 "Actualícelas con docs/integration-release.md y vuelva a correr este script.")


def nodos(k):
    lista = []
    for n in k.json("get", "nodes")["items"]:
        etiquetas = n["metadata"].get("labels", {})
        lista.append({
            "nombre": n["metadata"]["name"],
            "ip": next((a["address"] for a in n["status"].get("addresses", []) if a["type"] == "InternalIP"), None),
            "listo": any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"].get("conditions", [])),
            "plano_de_control": "node-role.kubernetes.io/control-plane" in etiquetas
                                or "node-role.kubernetes.io/master" in etiquetas,
        })
    return lista


def endpoints_listos(k, servicio):
    """Nombres de los Pods listos (y que no están terminando) en los EndpointSlices de un Service."""
    slices = k.json("get", "endpointslices", "-l", f"kubernetes.io/service-name={servicio}")
    return sorted({e["targetRef"]["name"] for s in slices["items"] for e in s.get("endpoints") or []
                   if e.get("targetRef") and e.get("conditions", {}).get("ready") is True
                   and e["conditions"].get("terminating") is not True})


def pod_listo(pod):
    return (not pod["metadata"].get("deletionTimestamp")
            and any(c["type"] == "Ready" and c["status"] == "True" for c in pod["status"].get("conditions", [])))


def puerto_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def reenvios(contexto, destinos):
    """kubectl port-forward a cada (recurso, puerto), p. ej. ("pod/x", 8080). Entrega los puertos locales y
    cierra los reenvíos al salir."""
    procesos, puertos = [], []
    try:
        for recurso, remoto in destinos:
            puerto = puerto_libre()
            procesos.append(subprocess.Popen(["kubectl", "--context", contexto, "-n", NS, "port-forward", recurso,
                                              f"{puerto}:{remoto}"], stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL))
            puertos.append(puerto)
        limite = time.monotonic() + 30
        for puerto in puertos:
            while True:
                try:
                    socket.create_connection(("127.0.0.1", puerto), timeout=1).close()
                    break
                except OSError:
                    if time.monotonic() > limite:
                        raise RuntimeError(f"El port-forward al puerto local {puerto} no respondió")
                    time.sleep(0.5)
        yield puertos
    finally:
        for p in procesos:
            p.terminate()


class EtiquetaTemporal:
    """Marca de laboratorio en el namespace que exige un ejecutor existente. Solo quita la que puso."""

    def __init__(self, k, clave):
        self.k, self.clave = k, clave
        self.estaba = self.puesta()

    def puesta(self):
        return self.k.json("get", "namespace", NS)["metadata"].get("labels", {}).get(self.clave) == "true"

    def poner(self):
        self.k("label", "namespace", NS, f"{self.clave}=true", "--overwrite")

    def quitar(self):
        if not self.estaba:
            self.k("label", "namespace", NS, f"{self.clave}-", check=False)
        if self.puesta() != self.estaba:
            return f"No se pudo quitar la marca {self.clave}. Use: kubectl label namespace {NS} {self.clave}-"
        return f"La marca {self.clave} del namespace quedó como estaba."


# ---------------------------------------------------------------- sesiones de prueba

def crear_sesion(origen, destino, titulo):
    print(f"\n{titulo}: escriba el usuario y la clave de una cuenta de prueba existente.")
    subprocess.run([sys.executable, "-B", str(SESION), "--origin", origen, "--output", str(destino)], check=True)


def leer_token(ruta):
    return json.loads(Path(ruta).read_text(encoding="utf-8"))["token"]


def pedir_cuenta(host, titulo):
    """Pide usuario y clave, inicia sesión por la entrada web y devuelve {usuario, clave, token, id}.
    La clave solo vive en memoria (la usan los inicios de sesión legítimos del ensayo)."""
    import getpass
    print(f"\n{titulo}: escriba el usuario y la clave de una cuenta de prueba existente.")
    usuario = input("Usuario: ").strip()
    clave = getpass.getpass("Clave: ")
    r = peticion(host, 30443, "POST", "/api/auth/login", {"username": usuario, "password": clave})
    token = (json_de(r) or {}).get("accessToken")
    if r["estado"] != 200 or not token:
        raise RuntimeError(f"No se pudo iniciar sesión con esa cuenta (HTTP {r['estado']})")
    return {"usuario": usuario, "clave": clave, "token": token, "id": reclamos(token).get("sub")}


def reclamos(token):
    import base64
    cuerpo = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(cuerpo + "=" * (-len(cuerpo) % 4)))


@contextlib.contextmanager
def carpeta_privada(prefijo):
    """Carpeta temporal 0700 fuera del repositorio para tokens; se borra siempre."""
    ruta = Path(tempfile.mkdtemp(prefix=prefijo))
    try:
        yield ruta
    finally:
        shutil.rmtree(ruta, ignore_errors=True)


# ---------------------------------------------------------------- HTTP hacia la entrada pública

def contexto_tls(minima=None, maxima=None, ca=None, verificar=True):
    ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    if not verificar:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    if minima:
        ctx.minimum_version = minima
    if maxima:
        ctx.maximum_version = maxima
    return ctx


class _ConexionConNombre(http.client.HTTPSConnection):
    """HTTPS a una dirección (p. ej. 127.0.0.1 de un port-forward) verificando el certificado de otro nombre."""

    def __init__(self, host, port, nombre, **kw):
        super().__init__(host, port, **kw)
        self._nombre = nombre

    def connect(self):
        sock = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self._nombre)


def peticion(host, puerto, metodo, ruta, cuerpo=None, cabeceras=None, tls=True, timeout=10, ctx=None,
             nombre_tls=None):
    """Una petición en una conexión nueva. Devuelve dict con estado, cabeceras, cuerpo y segundos.
    estado 0 = error de red (tipo en «error»). nombre_tls: nombre que debe tener el certificado."""
    inicio = time.monotonic()
    datos = cuerpo if isinstance(cuerpo, (bytes, type(None))) else json.dumps(cuerpo).encode()
    h = {"Content-Type": "application/json"} if datos is not None else {}
    h.update(cabeceras or {})
    try:
        if tls and nombre_tls:
            conexion = _ConexionConNombre(host, puerto, nombre_tls, timeout=timeout, context=ctx or contexto_tls())
        elif tls:
            conexion = http.client.HTTPSConnection(host, puerto, timeout=timeout, context=ctx or contexto_tls())
        else:
            conexion = http.client.HTTPConnection(host, puerto, timeout=timeout)
        try:
            conexion.request(metodo, ruta, body=datos, headers=h)
            r = conexion.getresponse()
            contenido = r.read()
            return {"estado": r.status, "cabeceras": {k.lower(): v for k, v in r.getheaders()},
                    "set_cookie": r.msg.get_all("Set-Cookie") or [], "cuerpo": contenido,
                    "s": time.monotonic() - inicio, "error": None}
        finally:
            conexion.close()
    except (OSError, http.client.HTTPException, ssl.SSLError) as error:
        return {"estado": 0, "cabeceras": {}, "set_cookie": [], "cuerpo": b"", "s": time.monotonic() - inicio,
                "error": f"{type(error).__name__}: {error}"[:200]}


def json_de(respuesta):
    try:
        datos = json.loads(respuesta["cuerpo"] or b"null")
    except ValueError:
        return None
    return datos


def codigo_error(respuesta):
    datos = json_de(respuesta)
    error = datos.get("error") if isinstance(datos, dict) else None
    return error.get("code") if isinstance(error, dict) else None


def puertos_abiertos(objetivos, timeout=1.5):
    """{(host, puerto): True si acepta una conexión TCP}. En paralelo."""
    def probar(objetivo):
        try:
            with socket.create_connection(objetivo, timeout=timeout):
                return objetivo, True
        except OSError:
            return objetivo, False
    with ThreadPoolExecutor(max_workers=64) as hilos:
        return dict(hilos.map(probar, objetivos))


def puertos_de_servicios(k):
    """Puertos (de Service y de contenedor) de los componentes, sin los NodePort publicados."""
    puertos = {}
    for s in k.json("get", "services")["items"]:
        for p in s["spec"].get("ports", []):
            for valor in (p.get("port"), p.get("targetPort")):
                if isinstance(valor, int):
                    puertos.setdefault(valor, set()).add(s["metadata"]["name"])
    for extra, nombre in ((15672, "rabbitmq (administración)"), (8000, "reverse proxy (HTTP interno)")):
        puertos.setdefault(extra, set()).add(nombre)
    return {p: ", ".join(sorted(n)) for p, n in sorted(puertos.items())}


# ---------------------------------------------------------------- ejecución protegida

@contextlib.contextmanager
def sin_ctrl_c():
    """Que un segundo Ctrl+C no corte la restauración del clúster."""
    anterior = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, anterior)


def _interrumpir(_senal, _marco):
    raise KeyboardInterrupt


def correr_protegido(carpeta, meta, cuerpo, limpieza=None):
    """Corre cuerpo(); anota el error si lo hay; siempre corre limpieza() y guarda los metadatos.
    limpieza devuelve una lista de notas para el informe. Devuelve el código de salida."""
    signal.signal(signal.SIGTERM, _interrumpir)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, _interrumpir)
    codigo = 0
    try:
        resultado = cuerpo()
        codigo = resultado if isinstance(resultado, int) else 0
    except KeyboardInterrupt:
        meta["error"] = "Ensayo interrumpido con Ctrl+C."
        codigo = 130
    except Exception as error:
        meta["error"] = f"El ensayo se detuvo: {str(error).rstrip('.')}."
        codigo = 1
    finally:
        if limpieza:
            with sin_ctrl_c():
                try:
                    meta["limpieza"] = limpieza() or []
                except Exception as error:
                    meta["limpieza"] = [f"La limpieza falló: {error}. Revise el clúster a mano."]
            for nota in meta["limpieza"]:
                print("Limpieza:", nota)
        meta["fin"] = ahora().isoformat()
        guardar(carpeta, meta)
    if meta.get("error"):
        print("\n" + meta["error"])
    return codigo


def seguir_proceso(orden, salida, minutos_aviso=0.5, entorno=None, cwd=None):
    """Corre un ejecutor existente con su salida en un archivo y avisa cada 30 s de que sigue en marcha."""
    with Path(salida).open("w", encoding="utf-8") as registro:
        proceso = subprocess.Popen(orden, stdout=registro, stderr=subprocess.STDOUT, text=True, env=entorno,
                                   cwd=cwd)
        inicio, aviso = time.monotonic(), 60 * minutos_aviso
        try:
            while proceso.poll() is None:
                time.sleep(1)
                transcurrido = int(time.monotonic() - inicio)
                if transcurrido >= aviso:
                    print(f"  ... {transcurrido // 60} min {transcurrido % 60:02d} s")
                    aviso += 60 * minutos_aviso
        except KeyboardInterrupt:
            # El ejecutor recibe el mismo Ctrl+C y restaura lo suyo; se espera a que termine.
            with sin_ctrl_c():
                try:
                    proceso.wait(timeout=600)
                except subprocess.TimeoutExpired:
                    proceso.terminate()
            raise
    return proceso.returncode


# ---------------------------------------------------------------- PDF

TINTA, SUAVE, FONDO, BORDE = "#1F1B16", "#6B6255", "#F8F5EC", "#D9D2BF"
AZUL, NARANJA, GRIS, CELESTE = "#0072B2", "#E69F00", "#8C8C8C", "#56B4E9"
VERDE, ROJO, AMBAR, MORADO = "#2E7D32", "#C62828", "#F9A825", "#7B4F9E"
COLOR_RESULTADO = {"Cumple": "#DCEFD9", "No cumple": "#F6D5D2", "Sin datos": "#ECE9E2", "Incompleta": "#FCEBC5",
                   "Medido": "#DCE8F5", "No evaluado": "#ECE9E2"}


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

    def ejes(self, alto, filas=1, separacion=0.55, izquierda=0.8, abajo=0.5, arriba=0.3, derecha=0.1):
        self.cabe(alto)
        util = (alto - abajo - arriba - separacion * (filas - 1)) / filas
        lista = []
        for n in range(filas):
            y0 = self.y - arriba - (n + 1) * util - n * separacion
            lista.append(self.fig.add_axes([(self.M + izquierda) / self.W, y0 / self.H,
                                            (self.W - 2 * self.M - izquierda - derecha) / self.W, util / self.H]))
        self.y -= alto
        return lista

    def cerrar(self):
        self.pdf.savefig(self.fig)
        self.plt.close(self.fig)
        self.pdf.close()


def estilo(ax, rejilla="y"):
    for lado in ("top", "right"):
        ax.spines[lado].set_visible(False)
    for lado in ("left", "bottom"):
        ax.spines[lado].set_color(BORDE)
    ax.tick_params(labelsize=7.5, colors=SUAVE)
    if rejilla:
        ax.grid(axis=rejilla, color="#EEEAE0", linewidth=0.6)
    ax.set_axisbelow(True)


def sin_datos(ax, texto="Sin datos"):
    ax.text(0.5, 0.5, texto, ha="center", va="center", transform=ax.transAxes, color=SUAVE, size=8.5)
    ax.set_xticks([])
    ax.set_yticks([])


def marcas_eje(ax):
    """Marcas legibles en un eje logarítmico de segundos: 20 ms, 100 ms, 0,5 s, 3 s…"""
    from matplotlib.ticker import NullLocator
    bajo, alto = ax.get_ylim()
    marcas = [m for m in (0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 3, 5, 10, 15, 20, 30) if bajo <= m <= alto]
    ax.set_yticks(marcas, [f"{m * 1000:.0f} ms" if m < 1 else f"{m:g} s" for m in marcas])
    ax.yaxis.set_minor_locator(NullLocator())


def leyenda(ax, elementos, columnas=4):
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color=c, label=t) for t, c in elementos], fontsize=7, ncol=columnas, frameon=False,
              loc="lower left", bbox_to_anchor=(0, 1.0))


def ms(valor):
    return "—" if valor is None else f"{valor * 1000:.0f} ms"


def seg(valor, decimales=1):
    return "—" if valor is None else f"{valor:.{decimales}f} s"


def pct(a, b):
    return "—" if not b else f"{a} de {b} ({100 * a / b:.0f} %)"


def encabezado(pdf, titulo, subtitulo, filas, meta):
    pdf.texto(titulo, size=17, peso="bold", despues=0.04)
    pdf.texto(subtitulo, size=10.5, color=SUAVE, despues=0.18)
    pdf.tabla([["Dato", "Valor"]] + filas, [0.27, 0.73])
    if meta.get("error"):
        pdf.texto(meta["error"] + " Los resultados que siguen son parciales.", size=9.5, peso="bold", color=ROJO)


def fila_fecha(meta):
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    return ["Fecha (UTC)", f"{fecha} a {meta.get('fin', '')[11:19]}"]


def fila_imagenes(meta):
    return ["Imágenes", "\n".join(imagen_corta(i) for lista in meta.get("imagenes", {}).values() for i in lista)
            or "—"]


def tabla_escenario(pdf, elementos):
    filas = [["Elemento", "En este ensayo"]] + [list(e) for e in elementos]
    pdf.bloque("Escenario", pdf.alto_tabla(filas, [0.18, 0.82]))
    pdf.tabla(filas, [0.18, 0.82])


def tabla_criterios(pdf, criterios, titulo="Resultado", nota=None):
    """criterios: [(texto, resultado, detalle)] con resultado en COLOR_RESULTADO."""
    filas = [["Criterio", "Resultado", "Detalle"]] + [list(c) for c in criterios]
    anchos = [0.44, 0.13, 0.43]
    pdf.bloque(titulo, pdf.alto_tabla(filas, anchos))
    pdf.tabla(filas, anchos, fondos={(i + 1, 1): COLOR_RESULTADO.get(c[1], FONDO) for i, c in enumerate(criterios)})
    if nota:
        pdf.texto(nota, size=8, color=SUAVE)


def notas(pdf, lista, meta, carpeta):
    """Notas, limpieza y ruta de los datos; si caben en una página, no se separan del título."""
    textos = ([(f"• {n}", 8.5, TINTA, 0.0) for n in lista]
              + [(f"• Al terminar: {n}", 8.5, TINTA, 0.0) for n in meta.get("limpieza", [])]
              + [(f"Datos crudos: {ruta_legible(carpeta)}", 8, SUAVE, 0.06)])
    ancho = pdf.W - 2 * pdf.M
    alto = sum(antes + len(pdf.partir(t, ancho, size)) * size * 1.4 / 72 + 0.08 for t, size, _, antes in textos)
    pdf.bloque("Notas del ensayo", alto)
    for t, size, color, antes in textos:
        pdf.texto(t, size=size, color=color, antes=antes)


def veredicto(condicion, hay_datos=True):
    if not hay_datos:
        return "Sin datos"
    return "Cumple" if condicion else "No cumple"
