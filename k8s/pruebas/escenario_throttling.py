#!/usr/bin/env python3
"""Escenario de rendimiento PS2: throttling de Game Logic, con y sin el patrón, e informe en PDF.

Ejecútelo en PC-A (Linux), desde la raíz del repositorio, con kubectl apuntando al clúster y k6 instalado:

    python3 k8s/pruebas/escenario_throttling.py            # protocolo: creación 90 s y jugadas 60 s por ensayo
    python3 k8s/pruebas/escenario_throttling.py --rapido   # creación 60 s y jugadas 30 s por ensayo

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Comprueba k6, que Game Logic use una imagen por digest posterior al throttling y sus 3 réplicas.
  3. Crea 30 cuentas sintéticas (thr<aleatorio><n>) con claves aleatorias que solo viven en memoria: la cuota
     de seguridad admite 5 creaciones por minuto y cuenta, y la ráfaga es de 120 por minuto.
  4. Marca el namespace como laboratorio (testing.insightfulgames/throttling) y corre
     performance/throttling/run.py: para creaciones y para jugadas, la misma ráfaga con el limitador
     desactivado, activado, activado y desactivado (GAME_LOGIC_THROTTLING_ENABLED).
  5. Ese ejecutor siempre repone el ajuste original de Game Logic. Al final este script borra las cuentas
     sintéticas (y con ellas sus partidas) y quita la marca si la puso.
  6. Escribe out/throttling-escenario/<fecha>/informe-throttling.pdf con gráficas y resultados.

Tarda unos 45 minutos (--rapido: unos 30): cada cambio de modo reinicia Game Logic y espera el periodo del cupo.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/throttling-escenario/<fecha>
"""

import gzip
import json
import math
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import subprocess
import sys
import time

from escenarios_comun import (
    AMBAR, AZUL, ROJO, ROOT, SUAVE, VERDE, EtiquetaTemporal, Kube, Pdf, ahora, cargar,
    carpeta_privada, confirmar, contexto_activo, correr_protegido, encabezado, estilo, fila_fecha, fila_imagenes,
    guardar, host_de, imagenes_de, json_de, leer_fecha, leyenda, nodos, notas, nueva_carpeta, origen_del_cluster,
    peticion, principal, seguir_proceso, sin_datos, tabla_criterios, tabla_escenario, veredicto,
    IMAGEN_ANTERIOR,
)

LOGICA = "game-logic-component"
EJECUTOR = ROOT / "performance" / "throttling" / "run.py"
ETIQUETA = "testing.insightfulgames/throttling"
LIMITE_MS = 500
CARGAS = (("creation", "Creación de partidas", 201), ("movement", "Jugadas", 200))
RESULTADOS = (("accepted", "admitida", VERDE), ("limited", "rechazada por cupo (429)", AMBAR),
              ("security_limited", "cuota de seguridad", AZUL), ("unexpected", "error inesperado", ROJO))


# ---------------------------------------------------------------- cuentas sintéticas

def crear_cuentas(host, n, privado):
    sufijo = secrets.token_hex(3)
    cuentas = []
    print(f"\nCreando {n} cuentas sintéticas thr{sufijo}NN...")
    for i in range(n):
        usuario, clave = f"thr{sufijo}{i:02d}", secrets.token_urlsafe(18)
        r = peticion(host, 30443, "POST", "/api/auth/register", {"username": usuario, "password": clave})
        if r["estado"] != 201:
            raise RuntimeError(f"El registro de la cuenta sintética {i + 1} devolvió HTTP {r['estado']}")
        time.sleep(0.2)
        cuenta = {"usuario": usuario, "clave": clave, "ruta": privado / f"sesion-{i:02d}.json"}
        iniciar_sesion(host, cuenta)
        cuentas.append(cuenta)
        time.sleep(0.2)
    return cuentas


def iniciar_sesion(host, cuenta):
    r = peticion(host, 30443, "POST", "/api/auth/login", {"username": cuenta["usuario"], "password": cuenta["clave"]})
    token = (json_de(r) or {}).get("accessToken")
    if r["estado"] != 200 or not token:
        raise RuntimeError(f"El inicio de sesión de {cuenta['usuario']} devolvió HTTP {r['estado']}")
    cuenta["token"] = token
    if cuenta["ruta"].exists():
        cuenta["ruta"].unlink()
    fd = os.open(cuenta["ruta"], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"token": token}, f)


def borrar_cuentas(host, cuentas):
    borradas = 0
    for cuenta in cuentas:
        try:
            iniciar_sesion(host, cuenta)
            r = peticion(host, 30443, "DELETE", "/api/auth/account",
                         cabeceras={"Cookie": f"session={cuenta['token']}"}, timeout=70)
            borradas += r["estado"] == 204
        except RuntimeError:
            pass
        time.sleep(0.3)
    return borradas


# ---------------------------------------------------------------- ensayo

def ensayo(args):
    if shutil.which("k6") is None:
        raise SystemExit("Falta k6. Instálelo (por ejemplo: sudo snap install k6) y vuelva a correr el script.")
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    despliegue = k.json("get", "deployment", LOGICA)
    contenedor = next(c for c in despliegue["spec"]["template"]["spec"]["containers"] if c["name"] == "game-logic")
    imagen = contenedor["image"]
    if IMAGEN_ANTERIOR in imagen:
        raise SystemExit(f"Game Logic usa la imagen {IMAGEN_ANTERIOR}, anterior al throttling. Actualícela con "
                         "docs/integration-release.md y vuelva a correr este script.")
    if not re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", imagen):
        raise SystemExit("El ejecutor exige que Game Logic use su imagen por digest (repo@sha256:…), como deja "
                         "docs/integration-release.md.")
    propias = set(subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True).stdout.split()) \
        if shutil.which("tailscale") else set()
    otros = [n for n in nodos(k) if n["ip"] and n["ip"] not in propias]
    if not otros:
        raise SystemExit("No se encontró otro nodo para medir la red.")
    par = sorted(otros, key=lambda n: n["plano_de_control"])[0]
    tasas = ["--creation-duration", "60", "--movement-duration", "30"] if args.rapido else []
    cuentas_n = math.ceil(120 / 4)
    imagenes = imagenes_de(k, [LOGICA])
    print(f"Contexto: {contexto}\nEntrada:  {origen}\nImagen de Game Logic: {imagen}\nSonda de red hacia: "
          f"{par['nombre']} ({par['ip']})")
    confirmar(args, f"El ensayo crea {cuentas_n} cuentas sintéticas, reinicia Game Logic 8 veces y envía ráfagas de "
                    "creaciones y jugadas. Al final borra las cuentas. Dura " +
                    ("unos 30 minutos." if args.rapido else "unos 45 minutos."))

    carpeta = nueva_carpeta("throttling-escenario")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes,
            "rapido": args.rapido, "par": par, "cuentas": cuentas_n}
    guardar(carpeta, meta)
    marca = EtiquetaTemporal(k, ETIQUETA)
    estado = {"cuentas": []}

    def cuerpo():
        with carpeta_privada("ig-thr-") as privado:
            estado["cuentas"] = crear_cuentas(host_de(origen), cuentas_n, privado)
            marca.poner()
            sesiones = [a for c in estado["cuentas"] for a in ("--session", str(c["ruta"]))]
            print("\nCorriendo performance/throttling/run.py ...")
            salida = carpeta / "salida-run.txt"
            codigo = seguir_proceso([sys.executable, "-B", str(EJECUTOR), "--execute", "--test-context", contexto,
                                     "--origin", origen, "--peer-ip", par["ip"], "--image", imagen, *sesiones,
                                     *tasas], salida, minutos_aviso=1, cwd=str(ROOT))
        meta["codigo_run"] = codigo
        texto = salida.read_text(encoding="utf-8")
        hallado = re.search(r"Evidence: (.+)", texto)
        if not hallado:
            raise RuntimeError("run.py no creó su carpeta de evidencia; revise salida-run.txt")
        copiar_evidencia(Path(hallado.group(1).strip()), carpeta, meta)
        if codigo:
            meta["aviso"] = [l for l in texto.splitlines() if l.strip()][-1][:300]
        return codigo

    def limpieza():
        notas_ = [marca.quitar()]
        if estado["cuentas"]:
            print(f"\nBorrando las {len(estado['cuentas'])} cuentas sintéticas...")
            with carpeta_privada("ig-thr-") as privado:
                for c in estado["cuentas"]:
                    c["ruta"] = privado / c["ruta"].name
                borradas = borrar_cuentas(host_de(origen), estado["cuentas"])
            notas_.append(f"Se borraron {borradas} de {len(estado['cuentas'])} cuentas sintéticas y sus partidas.")
        if "evidencia" not in meta:
            ultima = sorted((ROOT / "out/throttling").glob("run-*"), key=lambda p: p.stat().st_mtime)
            if ultima and ultima[-1].stat().st_mtime > leer_fecha(meta["inicio"]).timestamp():
                copiar_evidencia(ultima[-1], carpeta, meta)
        return notas_

    codigo = correr_protegido(carpeta, meta, cuerpo, limpieza)
    print("\nInforme:", informe(carpeta))
    return codigo


def copiar_evidencia(origen, carpeta, meta):
    """Copia el plan, los ensayos y una versión compacta de las muestras de k6."""
    meta["evidencia"] = str(origen.relative_to(ROOT) if origen.is_relative_to(ROOT) else origen)
    for nombre in ("plan.json", "runs.json", "restored.json"):
        if (origen / nombre).exists():
            shutil.copy(origen / nombre, carpeta / nombre)
    for archivo in sorted(origen.glob("*.samples.ndjson")):
        nombre = archivo.name.split(".")[0]
        puntos = []
        abrir = gzip.open if archivo.suffix == ".gz" else open
        with abrir(archivo, "rt", encoding="utf-8") as f:
            for linea in f:
                try:
                    d = json.loads(linea)
                except ValueError:
                    continue
                if d.get("type") == "Point" and d.get("metric") == "throttling_elapsed_ms":
                    puntos.append([d["data"]["time"], d["data"]["tags"].get("outcome"), d["data"]["value"]])
        resumen = cargar(origen / f"{nombre}.summary.json") or {}
        caidas = resumen.get("metrics", {}).get("dropped_iterations", {}).get("values", {}).get("count", 0)
        guardar(carpeta, {"muestras": puntos, "omitidas": caidas}, f"muestras-{nombre}.json")
    guardar(carpeta, meta)


# ---------------------------------------------------------------- análisis

def leer(carpeta):
    plan = cargar(carpeta / "plan.json") or {}
    ensayos = {r["run"]: r for r in (cargar(carpeta / "runs.json") or [])}
    filas = []
    for nombre, modo, tasa, duracion in plan.get("runs", []):
        datos = cargar(carpeta / f"muestras-{nombre}.json")
        if not datos:
            continue
        muestras = datos["muestras"]
        t0 = min((leer_fecha(m[0]) for m in muestras), default=None)
        filas.append({
            "nombre": nombre, "carga": nombre.split("-")[0], "activo": modo == "true", "tasa": tasa,
            "duracion": duracion, "ofrecidas": tasa * duracion // 60, "omitidas": datos.get("omitidas", 0),
            "comparable": ensayos.get(nombre, {}).get("comparable_pods"),
            "por_resultado": {r: [m[2] for m in muestras if m[1] == r] for r, _, _ in RESULTADOS},
            "puntos": [((leer_fecha(m[0]) - t0).total_seconds(), m[1], m[2]) for m in muestras] if t0 else [],
        })
    return plan, filas


def criterios(filas):
    def grupo(carga, activo):
        return [f for f in filas if f["carga"] == carga and f["activo"] == activo]

    lista = []
    for carga, nombre, _ in CARGAS:
        on, off = grupo(carga, True), grupo(carga, False)
        maximo = max([max(f["por_resultado"][r], default=0) for f in on for r in ("accepted", "limited")], default=None)
        admit = sum(len(f["por_resultado"]["accepted"]) for f in on)
        limit = sum(len(f["por_resultado"]["limited"]) for f in on)
        lista.append((f"{nombre} con el patrón: se admiten y se rechazan (429) solicitudes, todas en menos de 500 ms",
                      veredicto(admit > 0 and limit > 0 and maximo is not None and maximo < LIMITE_MS, bool(on)),
                      f"{admit} admitidas, {limit} rechazadas; máximo {maximo:.0f} ms" if on and maximo is not None
                      else "—"))
        rechazos_off = sum(len(f["por_resultado"]["limited"]) for f in off)
        lista.append((f"{nombre} sin el patrón y a la misma tasa: Game Logic no rechaza nada",
                      veredicto(rechazos_off == 0, bool(off)), f"{rechazos_off} rechazos de cupo" if off else "—"))
    omitidas = sum(f["omitidas"] for f in filas)
    inesperados = sum(len(f["por_resultado"]["unexpected"]) + len(f["por_resultado"]["security_limited"])
                      for f in filas)
    lista.append(("Cero iteraciones omitidas y cero errores ajenos al cupo en todos los ensayos",
                  veredicto(omitidas == 0 and inesperados == 0, bool(filas)),
                  f"{omitidas} omitidas · {inesperados} errores ajenos al cupo"))
    lista.append(("Pods sin cambios durante cada ensayo (comparabilidad)",
                  veredicto(all(f["comparable"] for f in filas), bool(filas)),
                  f"{sum(bool(f['comparable']) for f in filas)} de {len(filas)} ensayos comparables"))
    return lista


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    from matplotlib.ticker import FixedLocator, NullLocator
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    plan, filas = leer(carpeta)
    cuotas = plan.get("quotas", {})
    ruta = carpeta / "informe-throttling.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Throttling de Game Logic en K3s · {fecha} UTC")
    encabezado(pdf, "Escenario de rendimiento PS2: Throttling",
               "InsightfulGames · Prototipo 4 · la misma ráfaga con el limitador desactivado y activado", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entrada probada", f"{meta.get('origen', '')} (creaciones, web) y puerto 30444 (jugadas, móvil)"],
                   fila_imagenes(meta),
                   ["Cupos por réplica", f"creación {cuotas.get('CREATION_LIMIT', '10')} cada "
                                         f"{cuotas.get('CREATION_PERIOD_SECONDS', '30')} s · jugadas "
                                         f"{cuotas.get('MOVEMENT_LIMIT', '10')} cada "
                                         f"{cuotas.get('MOVEMENT_PERIOD_SECONDS', '10')} s"],
                   ["Cuentas", f"{meta.get('cuentas', '—')} sintéticas (creadas y borradas por el script)"],
               ], meta)
    if meta.get("aviso"):
        pdf.texto(f"Aviso del ejecutor: {meta['aviso']}", size=8.5, color=SUAVE)
    tabla_escenario(pdf, [
        ("Fuente", "Clientes que crean partidas o juegan en ráfaga."),
        ("Estímulo", "Más de 10 creaciones en 30 s o más de 10 jugadas en 10 s por réplica: 120 creaciones/min y "
                     "240 jugadas/min a tasa constante."),
        ("Artefacto", "Game Logic (3 réplicas) con un limitador Resilience4j por proceso. Sin el patrón: "
                      "GAME_LOGIC_THROTTLING_ENABLED=false."),
        ("Entorno", "Operación normal en K3s con 3 Pods de Game Logic, 3 gateways web y 1 móvil, con WAF, TLS y "
                    "NetworkPolicies."),
        ("Respuesta", "Las operaciones admitidas se procesan (201/200); el exceso se rechaza al instante con 429 "
                      "antes de escribir o publicar eventos, y la conexión sigue usable."),
        ("Medida", "Cada respuesta admitida o rechazada en menos de 500 ms; cero iteraciones omitidas y cero errores "
                   "ajenos al cupo; sin el patrón, Game Logic no rechaza nada."),
    ])
    tabla_criterios(pdf, criterios(filas))

    for carga, nombre, _ in CARGAS:
        propias = [f for f in filas if f["carga"] == carga]
        pdf.bloque(f"{nombre}: latencia de cada solicitud por ensayo", 3.3,
                   "Cada punto es una solicitud; color según su resultado. La línea marca 500 ms. Los ensayos van en el "
                   "orden en que corrieron (desactivado, activado, activado, desactivado).")
        ax = pdf.ejes(3.3, arriba=0.45)[0]
        estilo(ax)
        if not propias:
            sin_datos(ax)
            continue
        azar = random.Random(7)
        for i, f in enumerate(propias):
            for clave, _, color in RESULTADOS:
                valores = f["por_resultado"][clave]
                ax.scatter([i + azar.uniform(-0.28, 0.28) for _ in valores], valores, s=5, color=color, alpha=0.7,
                           linewidths=0)
        ax.axhline(LIMITE_MS, color=SUAVE, linestyle="--", linewidth=0.8)
        ax.set_xticks(range(len(propias)), [f"{f['nombre'].split('-')[1]} · {'activado' if f['activo'] else 'desactivado'}"
                                            for f in propias], size=8)
        ax.set_ylabel("ms", size=8, color=SUAVE)
        ax.set_yscale("log")
        ax.yaxis.set_major_locator(FixedLocator([5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000]))
        ax.yaxis.set_minor_locator(NullLocator())
        ax.yaxis.set_major_formatter(lambda v, _: f"{v:.0f}")
        leyenda(ax, [(t, c) for _, t, c in RESULTADOS])

    filas_tabla = [["Ensayo", "Limitador", "Ofrec.", "Admit.", "429 cupo", "Otros err.", "Omit.",
                    "p95 admit.", "Máx. admit.", "Máx. 429"]]
    for f in filas:
        r = f["por_resultado"]
        p95 = sorted(r["accepted"])[int(0.95 * (len(r["accepted"]) - 1))] if r["accepted"] else None
        filas_tabla.append([f["nombre"], "activado" if f["activo"] else "desactivado", str(f["ofrecidas"]),
                            str(len(r["accepted"])), str(len(r["limited"])),
                            str(len(r["unexpected"]) + len(r["security_limited"])), str(f["omitidas"]),
                            "—" if p95 is None else f"{p95:.0f} ms",
                            f"{max(r['accepted']):.0f} ms" if r["accepted"] else "—",
                            f"{max(r['limited']):.0f} ms" if r["limited"] else "—"])
    anchos = [0.17, 0.11, 0.09, 0.09, 0.08, 0.09, 0.08, 0.1, 0.1, 0.09]
    pdf.bloque("Ensayos", pdf.alto_tabla(filas_tabla, anchos, size=7.4),
               "Ofrec.: solicitudes ofrecidas. Admit.: admitidas (201 o 200). 429 cupo: rechazadas por el limitador. "
               "Otros err.: errores ajenos al cupo. Omit.: iteraciones que k6 omitió.")
    pdf.tabla(filas_tabla, anchos, size=7.4)

    notas(pdf, [
        "El cupo es por proceso: cada réplica tiene el suyo, y el reparto del Service decide cuántas solicitudes "
        "llegan a cada una.",
        "Las jugadas usan una partida nueva por solicitud (preparada con el limitador apagado) y la misma jugada legal "
        "e2e4 en versión 0.",
        "Un 429 de la cuota de seguridad del gateway (RATE_LIMIT_EXCEEDED) se cuenta aparte: indica que faltaron "
        "cuentas, no throttling.",
        f"Evidencia completa del ejecutor: {meta.get('evidencia', '—')}.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


def opciones(cli):
    cli.add_argument("--rapido", action="store_true", help="Creación 60 s y jugadas 30 s por ensayo.")


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe, opciones=opciones))
