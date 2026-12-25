#!/usr/bin/env python3
"""Escenario de interoperabilidad PGN en K3s, con informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_pgn.py

Qué hace, en orden:
  1. La primera vez instala matplotlib, httpx y python-chess en ~/.cache/insightfulgames-pruebas.
  2. Comprueba el contexto y las imágenes del gateway web y de Game Logic.
  3. Pide el usuario y la clave de dos cuentas de prueba distintas: la primera importa las partidas y la
     segunda comprueba los permisos. Los tokens quedan en una carpeta temporal privada.
  4. Marca el namespace como laboratorio PGN y corre k8s/pruebas/pgn_interop.py a través del WAF:
     importa el corpus, lo reexporta, repite con la misma Idempotency-Key, envía archivos corruptos,
     prueba los permisos con la segunda cuenta, pide un análisis al Tutor y revisa las estadísticas.
     Al final quita la marca, aunque algo falle o se interrumpa con Ctrl+C.
  5. Escribe out/pgn/<fecha>/informe-pgn.pdf con gráficas y resultados.

Tarda entre 6 y 10 minutos: importa como mucho 4 partidas cada 65 s, por debajo de la cuota de Auth (5 por minuto).
Las partidas importadas quedan en la primera cuenta.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/pgn/<fecha>
"""

import argparse
from datetime import datetime, timezone
import importlib.util
import io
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
CORPUS = ROOT / "backend" / "api-gateway" / "escenarios" / "pgn" / "validos"
NS = "insightfulgames"
ETIQUETA = "testing.insightfulgames/pgn"
ORIGEN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")
IMAGEN_ANTERIOR = "b61c15f64927"   # imágenes anteriores al Circuit Breaker, al PGN y a la cuota compartida
DESPLIEGUES = ("api-gateway-component", "game-logic-component", "frontend-component")
REQUIEREN_PGN = ("api-gateway-component", "game-logic-component")
PAQUETES = ["matplotlib>=3.8", "httpx==0.27.0", "chess==1.11.2"]
RECHAZOS = ("ilegal", "sin_resultado_final", "resultado_contradictorio")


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
            pass   # el proceso hijo quita la marca del namespace y termina solo


# ---------------------------------------------------------------- utilidades

def ahora():
    return datetime.now(timezone.utc)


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


def etiqueta_puesta(k):
    return k.json("get", "namespace", NS)["metadata"].get("labels", {}).get(ETIQUETA) == "true"


# ---------------------------------------------------------------- ensayo

def correr_interop(contexto, origen, sesion1, sesion2, carpeta):
    print("\nCorriendo el ensayo PGN a través del WAF (entre 6 y 10 minutos)...")
    salida = carpeta / "salida-pgn_interop.txt"
    with salida.open("w", encoding="utf-8") as registro:
        proceso = subprocess.Popen(
            [sys.executable, "-B", str(PRUEBAS / "pgn_interop.py"), "--execute", "--test-context", contexto,
             "--origin", origen, "--session", str(sesion1), "--other-session", str(sesion2),
             "--output", str(carpeta / "resultados.json")],
            stdout=registro, stderr=subprocess.STDOUT, text=True)
        inicio, aviso = time.monotonic(), 30
        while proceso.poll() is None:
            time.sleep(1)
            transcurrido = int(time.monotonic() - inicio)
            if transcurrido >= aviso:
                print(f"  ... {transcurrido // 60} min {transcurrido % 60:02d} s")
                aviso += 30
    texto = salida.read_text(encoding="utf-8")
    if "Traceback" in texto:
        ultima = [linea for linea in texto.splitlines() if linea.strip()][-1]
        raise RuntimeError(f"pgn_interop.py falló con {ultima}")
    return proceso.returncode


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    imagenes = {d: [c["image"] for c in k.json("get", "deployment", d)["spec"]["template"]["spec"]["containers"]]
                for d in DESPLIEGUES}
    if any(IMAGEN_ANTERIOR in i for d in REQUIEREN_PGN for i in imagenes[d]):
        sys.exit(f"El gateway web o Game Logic usan imágenes {IMAGEN_ANTERIOR}, anteriores al PGN. "
                 "Actualícelas con docs/integration-release.md y vuelva a correr este script.")
    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    for d, lista in imagenes.items():
        print(f"{d}: {', '.join(lista)}")
    print(f"\nEl ensayo importa {len(list(CORPUS.glob('*.pgn')))} partidas en la primera cuenta y usa su cuota de "
          "importación durante unos minutos.")
    if not args.si and input("¿Continuar? [s/N] ").strip().lower() not in ("s", "si", "sí"):
        sys.exit("Cancelado.")

    carpeta = ROOT / "out" / "pgn" / ahora().strftime("%Y%m%dT%H%M%SZ")
    carpeta.mkdir(parents=True)
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes}
    guardar(carpeta, meta)
    privado = Path(tempfile.mkdtemp(prefix="ig-pgn-"))
    puesta_antes = etiqueta_puesta(k)
    codigo = 0
    try:
        sesion1, sesion2 = privado / "cuenta1.json", privado / "cuenta2.json"
        crear_sesion(origen, sesion1, "Cuenta 1 (importa las partidas)")
        crear_sesion(origen, sesion2, "Cuenta 2 (comprueba los permisos; debe ser distinta de la primera)")
        k("label", "namespace", NS, f"{ETIQUETA}=true", "--overwrite")
        meta["codigo_pgn_interop"] = correr_interop(contexto, origen, sesion1, sesion2, carpeta)
        codigo = meta["codigo_pgn_interop"]
    except KeyboardInterrupt:
        meta["error"] = "Ensayo interrumpido con Ctrl+C."
        codigo = 130
    except Exception as error:
        meta["error"] = f"El ensayo se detuvo: {str(error).rstrip('.')}."
        codigo = 1
    finally:
        anterior = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            if not puesta_antes:
                k("label", "namespace", NS, f"{ETIQUETA}-", check=False)
            meta["limpieza"] = ("La marca de laboratorio PGN del namespace quedó como estaba."
                                if etiqueta_puesta(k) == puesta_antes else
                                f"No se pudo quitar la marca. Use: kubectl label namespace {NS} {ETIQUETA}-")
        except Exception as error:
            meta["limpieza"] = f"No se pudo revisar la marca del namespace ({error})."
        finally:
            signal.signal(signal.SIGINT, anterior)
        shutil.rmtree(privado, ignore_errors=True)
        meta["fin"] = ahora().isoformat()
        guardar(carpeta, meta)
    if meta.get("error"):
        print("\n" + meta["error"])
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def leer_corpus():
    import chess.pgn
    partidas = []
    for archivo in sorted(CORPUS.glob("*.pgn")):
        juego = chess.pgn.read_game(io.StringIO(archivo.read_text(encoding="utf-8-sig")))
        cab = juego.headers
        jugadores = f"{cab.get('White', '?')} – {cab.get('Black', '?')}"
        descripcion = cab.get("Event", "")
        if jugadores != "? – ?":
            descripcion = f"{jugadores} · {descripcion}"
        partidas.append({"archivo": archivo.name, "descripcion": descripcion,
                         "medias": len(list(juego.mainline_moves())), "resultado": cab.get("Result", "*"),
                         "fen": "FEN" in cab})
    return partidas


def categorias(corpus):
    """(categoría, esperado, nombres de prueba esperados)."""
    archivos = [p["archivo"] for p in corpus]
    return [
        ("Importación", "201 Created por cada PGN válido del corpus", archivos),
        ("Ida y vuelta", "La exportación conserva jugadas, resultado y posición final; la partida queda "
                         "terminada e importada", [f"ida_vuelta/{a}" for a in archivos]),
        ("Idempotencia", "Repetir con la misma Idempotency-Key devuelve 200 y la misma partida",
         [f"idempotencia/{a}" for a in archivos]),
        ("Archivos corruptos", "400 VALIDATION_ERROR ante jugada ilegal, sin resultado final o resultado "
                               "contradictorio", list(RECHAZOS)),
        ("Historial intacto", "Los rechazos no cambian el historial", ["historial_tras_rechazo"]),
        ("Permisos", "Otra cuenta recibe 404 en una partida privada y la descarga después de compartirla",
         ["privado", "compartido"]),
        ("Tutor", "El análisis de una partida importada termina", ["tutor"]),
        ("Estadísticas", "Importar no cambia las estadísticas del usuario", ["estadisticas_sin_cambios"]),
    ]


def estado_categoria(nombres, pruebas):
    hechas = [pruebas[n] for n in nombres if n in pruebas]
    bien = sum(p["ok"] for p in hechas)
    if not hechas:
        return bien, "Sin datos"
    if bien < len(hechas):
        return bien, "No cumple"
    return bien, "Cumple" if len(hechas) == len(nombres) else "Incompleta"


# ---------------------------------------------------------------- PDF

TINTA, SUAVE, FONDO, BORDE = "#1F1B16", "#6B6255", "#F8F5EC", "#D9D2BF"
VERDE, ROJO, GRIS = "#2E7D32", "#C62828", "#BDB6A6"
COLOR_RESULTADO = {"Cumple": "#DCEFD9", "No cumple": "#F6D5D2", "Incompleta": "#FBEBC8", "Sin datos": "#ECE9E2"}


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

    def ejes(self, alto, izquierda=0.8, abajo=0.5, arriba=0.3):
        self.cabe(alto)
        ax = self.fig.add_axes([(self.M + izquierda) / self.W, (self.y - alto + abajo) / self.H,
                                (self.W - 2 * self.M - izquierda - 0.1) / self.W, (alto - abajo - arriba) / self.H])
        self.y -= alto
        return ax

    def cerrar(self):
        self.pdf.savefig(self.fig)
        self.plt.close(self.fig)
        self.pdf.close()


def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = json.loads((carpeta / "metadatos.json").read_text(encoding="utf-8"))
    archivo = carpeta / "resultados.json"
    resultados = json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else {"pruebas": []}
    pruebas = {p["prueba"]: p for p in resultados.get("pruebas", [])}
    corpus = leer_corpus()
    grupos = categorias(corpus)
    esperadas = sum(len(n) for _, _, n in grupos)
    superadas = sum(p["ok"] for p in pruebas.values())
    ruta = carpeta / "informe-pgn.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Interoperabilidad PGN en K3s · {fecha} UTC")

    pdf.texto("Escenario de interoperabilidad: PGN", size=17, peso="bold", despues=0.04)
    pdf.texto("InsightfulGames · Prototipo 4 · ensayo en el clúster K3s a través del WAF", size=10.5, color=SUAVE,
              despues=0.18)
    pdf.tabla([
        ["Dato", "Valor"],
        ["Fecha (UTC)", f"{fecha} a {meta.get('fin', '')[11:19]}"],
        ["Contexto de kubectl", meta.get("contexto", "")],
        ["Entrada probada", f"{meta.get('origen', '')}/api, con el WAF y el reverse proxy web"],
        ["Imágenes", "\n".join(imagen_corta(i) for lista in meta.get("imagenes", {}).values() for i in lista)],
        ["Corpus", f"{len(corpus)} partidas válidas de backend/api-gateway/escenarios/pgn/validos y 3 corruptas"],
    ], [0.24, 0.76])
    if meta.get("error"):
        pdf.texto(meta["error"] + " Los resultados que siguen son parciales.", size=9.5, peso="bold", color=ROJO)

    escenario = [
        ["Elemento", "En este ensayo"],
        ["Fuente", "Un usuario que trae partidas de una herramienta externa (Lichess, ChessBase, etc.) en PGN."],
        ["Estímulo", f"Importar {len(corpus)} PGN válidos y 3 corruptos, reexportar cada partida, repetir la "
                     "importación con la misma Idempotency-Key y pedir la partida desde otra cuenta."],
        ["Artefacto", "Adapter PGN del gateway web (python-chess) y validación de jugadas en Game Logic (chesslib)."],
        ["Entorno", "K3s en operación normal; entrada HTTPS por el WAF y el reverse proxy."],
        ["Respuesta", "201 y un PGN equivalente al reexportar; 200 con la misma partida al repetir; 400 sin escribir "
                      "ante archivos corruptos; 404 a otra cuenta salvo que se comparta; el Tutor analiza la partida "
                      "importada; las estadísticas no cambian."],
        ["Medida", "Pruebas superadas sobre el total. Criterio: todas."],
    ]
    pdf.bloque("Escenario", pdf.alto_tabla(escenario, [0.18, 0.82]))
    pdf.tabla(escenario, [0.18, 0.82])

    filas = [["Categoría", "Esperado", "Superadas", "Estado"]]
    fondos = {}
    for i, (nombre, esperado, nombres) in enumerate(grupos, start=1):
        bien, estado = estado_categoria(nombres, pruebas)
        filas.append([nombre, esperado, f"{bien} de {len(nombres)}", estado])
        fondos[i, 3] = COLOR_RESULTADO[estado]
    pdf.bloque("Resultado", pdf.alto_tabla(filas, [0.18, 0.54, 0.13, 0.15]) + 0.45)
    color = VERDE if superadas == esperadas and len(pruebas) == esperadas else ROJO
    pdf.texto(f"{superadas} de {esperadas} pruebas superadas", size=15, peso="bold", color=color, despues=0.1)
    pdf.tabla(filas, [0.18, 0.54, 0.13, 0.15], fondos=fondos)

    pdf.bloque("Pruebas por categoría", 3.1)
    ax = pdf.ejes(3.1, izquierda=1.35, abajo=0.45)
    nombres_cat = [g[0] for g in grupos]
    for fila, (_, _, nombres) in enumerate(grupos):
        bien = sum(pruebas[n]["ok"] for n in nombres if n in pruebas)
        mal = sum(not pruebas[n]["ok"] for n in nombres if n in pruebas)
        falta = len(nombres) - bien - mal
        izquierda = 0
        for cantidad, tono in ((bien, VERDE), (mal, ROJO), (falta, GRIS)):
            if cantidad:
                ax.barh(fila, cantidad, left=izquierda, color=tono, height=0.6)
                izquierda += cantidad
        ax.text(len(nombres) + 0.15, fila, f"{bien} de {len(nombres)}", va="center", size=7.5, color=TINTA)
    ax.set_yticks(range(len(nombres_cat)), nombres_cat, size=8)
    ax.invert_yaxis()
    ax.set_xlim(0, max(len(n) for _, _, n in grupos) + 1.6)
    ax.set_xlabel("Pruebas", size=8, color=SUAVE)
    for lado in ("top", "right"):
        ax.spines[lado].set_visible(False)
    ax.tick_params(labelsize=7.5, colors=SUAVE)
    from matplotlib.patches import Patch
    ax.legend(handles=[Patch(color=VERDE, label="superada"), Patch(color=ROJO, label="fallida"),
                       Patch(color=GRIS, label="no ejecutada")], fontsize=7, ncol=3, frameon=False,
              loc="lower left", bbox_to_anchor=(0, 1.0))

    alto = 0.34 * len(corpus) + 0.9
    pdf.bloque("Cada partida del corpus: importar, ida y vuelta e idempotencia", alto,
               "Verde: superada; rojo: fallida; gris: no se ejecutó (por ejemplo, porque la importación falló). "
               "El número es el código HTTP recibido.")
    ax = pdf.ejes(alto, izquierda=2.6, abajo=0.15, arriba=0.45)
    columnas = (("", "Importar"), ("ida_vuelta/", "Ida y vuelta"), ("idempotencia/", "Idempotencia"))
    for fila, partida in enumerate(corpus):
        for col, (prefijo, _) in enumerate(columnas):
            prueba = pruebas.get(prefijo + partida["archivo"])
            tono = GRIS if prueba is None else (VERDE if prueba["ok"] else ROJO)
            ax.add_patch(pdf.Rectangle((col + 0.04, fila + 0.06), 0.92, 0.88, color=tono))
            texto = "—" if prueba is None else str(prueba.get("status", "✓" if prueba["ok"] else "✗"))
            ax.text(col + 0.5, fila + 0.5, texto, ha="center", va="center", size=8, color="white", weight="bold")
    ax.set_xlim(0, len(columnas))
    ax.set_ylim(len(corpus), 0)
    ax.set_xticks([c + 0.5 for c in range(len(columnas))], [n for _, n in columnas], size=8)
    ax.xaxis.tick_top()
    ax.set_yticks([f + 0.5 for f in range(len(corpus))],
                  [textwrap.shorten(f"{p['archivo'][:2]} · {p['descripcion']}", 46, placeholder="…") for p in corpus],
                  size=7.5)
    ax.tick_params(length=0, colors=TINTA)
    for lado in ax.spines.values():
        lado.set_visible(False)

    esperado = {"ilegal": "400 VALIDATION_ERROR (1. Ke3)", "sin_resultado_final": "400 VALIDATION_ERROR",
                "resultado_contradictorio": "400 VALIDATION_ERROR", "historial_tras_rechazo": "Historial igual",
                "privado": "404 para la otra cuenta", "compartido": "200 después de compartir",
                "tutor": "Análisis completado (hasta 180 s)", "estadisticas_sin_cambios": "Estadísticas iguales"}
    filas = [["Prueba", "Esperado", "HTTP", "Resultado"]]
    fondos = {}
    for i, (nombre, texto) in enumerate(esperado.items(), start=1):
        prueba = pruebas.get(nombre)
        estado = "Sin datos" if prueba is None else ("Cumple" if prueba["ok"] else "No cumple")
        filas.append([nombre.replace("_", " "), texto, str(prueba.get("status", "—")) if prueba else "—", estado])
        fondos[i, 3] = COLOR_RESULTADO[estado]
    pdf.bloque("Rechazos, permisos, Tutor y estadísticas", pdf.alto_tabla(filas, [0.27, 0.4, 0.13, 0.2]))
    pdf.tabla(filas, [0.27, 0.4, 0.13, 0.2], fondos=fondos)

    filas = [["Archivo", "Partida", "Medias jugadas", "Resultado"]]
    for p in corpus:
        filas.append([p["archivo"], p["descripcion"] + (" (posición inicial FEN)" if p["fen"] else ""),
                      str(p["medias"]), p["resultado"]])
    pdf.bloque("Corpus", pdf.alto_tabla(filas, [0.33, 0.43, 0.12, 0.12], size=7.5))
    pdf.tabla(filas, [0.33, 0.43, 0.12, 0.12], size=7.5)

    pdf.titulo("Notas del ensayo")
    pdf.texto("• Un 403 del WAF cuenta como fallo de interoperabilidad de la entrada probada.", size=8.5)
    pdf.texto("• Las importaciones respetan la cuota de seguridad: como mucho 4 cada 65 s para la misma cuenta, por debajo del límite de 5 por minuto de Auth.",
              size=8.5)
    pdf.texto("• Comentarios, NAG y variantes del archivo original se descartan por diseño: se guarda la línea "
              "principal validada.", size=8.5)
    if meta.get("limpieza"):
        pdf.texto(f"• Al terminar: {meta['limpieza']}", size=8.5)
    pdf.texto(f"Datos crudos: {carpeta.relative_to(ROOT) if carpeta.is_relative_to(ROOT) else carpeta}", size=8,
              color=SUAVE, antes=0.06)
    pdf.cerrar()
    return ruta


# ---------------------------------------------------------------- entrada

def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--contexto", help="Contexto de kubectl. Por defecto, el activo.")
    cli.add_argument("--si", action="store_true", help="No pedir confirmación antes de empezar.")
    cli.add_argument("--solo-informe", type=Path, metavar="CARPETA", help="Rehacer el PDF de una corrida anterior.")
    args = cli.parse_args()
    preparar_python(["matplotlib", "httpx", "chess"], PAQUETES)
    if args.solo_informe:
        print("Informe:", informe(args.solo_informe))
        return 0
    return ensayo(args)


if __name__ == "__main__":
    raise SystemExit(main())
