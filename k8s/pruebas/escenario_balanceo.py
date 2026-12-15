#!/usr/bin/env python3
"""Escenario de rendimiento PS1: balanceo de carga del gateway web (1 frente a 3 réplicas), e informe en PDF.

Ejecútelo en PC-A (Linux), desde la raíz del repositorio, con kubectl apuntando al clúster y k6 instalado:

    python3 k8s/pruebas/escenario_balanceo.py            # protocolo completo: 12 ensayos, unos 35 minutos
    python3 k8s/pruebas/escenario_balanceo.py --rapido   # 30 solicitudes/s y conexiones nuevas, 60 s: unos 15 minutos

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Comprueba k6, los nodos pc-a y pc-b y que el script corra en PC-A (o use --ssh-pc-a para la sonda de red).
  3. Pide el usuario y la clave de una cuenta de prueba (el token queda en una carpeta temporal privada).
  4. Corre performance/load-balancer/run.py: la misma carga con 1 y 3 réplicas en el orden 1 → 3 → 3 → 1,
     a través del WAF; cada gateway marca las solicitudes que atiende y se mide CPU/memoria y la red.
  5. Ese ejecutor siempre devuelve el gateway a 3 réplicas, aunque algo falle o se interrumpa con Ctrl+C.
  6. Escribe out/balanceo/<fecha>/informe-balanceo.pdf con gráficas y resultados.

Mientras corre, la entrada web pasa por momentos con una sola réplica: úselo cuando nadie más use el clúster.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/balanceo/<fecha>
"""

from pathlib import Path
import re
import shutil
import subprocess
import sys

from escenarios_comun import (
    AZUL, CELESTE, GRIS, NARANJA, ROOT, SUAVE, TINTA, VERDE, MORADO, Kube, Pdf, ahora, cargar, carpeta_privada,
    confirmar, contexto_activo, correr_protegido, crear_sesion, encabezado, estilo, fila_fecha, fila_imagenes,
    guardar, imagenes_de, leyenda, nodos, notas, nueva_carpeta, origen_del_cluster, principal, seguir_proceso,
    sin_datos, tabla_criterios, tabla_escenario, veredicto,
)

GATEWAY = "api-gateway-component"
EJECUTOR = ROOT / "performance" / "load-balancer" / "run.py"
MODOS = {"reuse": "reutiliza conexiones", "fresh": "conexión nueva"}


def ip_local_de_tailscale():
    try:
        return subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=10).stdout.split()
    except (OSError, subprocess.TimeoutExpired):
        return []


def ensayo(args):
    if shutil.which("k6") is None:
        raise SystemExit("Falta k6. Instálelo (por ejemplo: sudo snap install k6, o "
                         "https://grafana.com/docs/k6/latest/set-up/install-k6/) y vuelva a correr el script.")
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    por_nombre = {n["nombre"]: n for n in nodos(k)}
    if not {"pc-a", "pc-b"} <= set(por_nombre):
        raise SystemExit("El ejecutor del balanceo mide la red entre los nodos pc-a y pc-b: no están en el clúster.")
    if args.ssh_pc_a:
        sonda = args.ssh_pc_a
    elif por_nombre["pc-a"]["ip"] in ip_local_de_tailscale():
        sonda = "local"
    else:
        raise SystemExit("Corra este script en PC-A (allí corre k6 en el protocolo) o indique --ssh-pc-a usuario@pc-a "
                         "para la sonda de red.")
    imagenes = imagenes_de(k, [GATEWAY])
    plan = ["--rates", "30", "--seconds", "60"] if args.rapido else []
    print(f"Contexto: {contexto}\nEntrada:  {origen}\nSonda de red: {sonda}")
    confirmar(args, ("Versión rápida: 8 ensayos de 60 s (unos 15 minutos)." if args.rapido else
                     "Protocolo completo: 12 ensayos de 90 s (unos 35 minutos).")
              + " El gateway web alterna entre 1 y 3 réplicas.")

    carpeta = nueva_carpeta("balanceo")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes,
            "rapido": args.rapido, "sonda": sonda}
    guardar(carpeta, meta)

    def cuerpo():
        with carpeta_privada("ig-lb-") as privado:
            sesion = privado / "sesion.json"
            crear_sesion(origen, sesion, "Cuenta de prueba")
            print("\nCorriendo performance/load-balancer/run.py ...")
            salida = carpeta / "salida-run.txt"
            codigo = seguir_proceso([sys.executable, "-B", str(EJECUTOR), "--execute", "--http-only",
                                     "--context", contexto, "--origin", origen, "--probe-host", sonda,
                                     "--session", str(sesion), *plan], salida, minutos_aviso=1)
        meta["codigo_run"] = codigo
        texto = salida.read_text(encoding="utf-8")
        hallado = re.search(r"Evidence directory: (\S+)", texto)
        if not hallado:
            raise RuntimeError("run.py no creó su carpeta de evidencia; revise salida-run.txt")
        copiar_evidencia(ROOT / hallado.group(1), carpeta, meta)
        if codigo:
            meta["aviso"] = [l for l in texto.splitlines() if l.strip()][-1][:300]
        return codigo

    def limpieza():
        d = k.json("get", "deployment", GATEWAY)
        listas = d["status"].get("readyReplicas", 0)
        ultima = sorted((ROOT / "evidence/load-balancer/runs").glob("lb-*"))
        if "evidencia" not in meta and ultima:
            copiar_evidencia(ultima[-1], carpeta, meta)
        return [f"El gateway web quedó con {listas} réplica(s) lista(s)."
                + ("" if listas == 3 else f" Use: kubectl -n insightfulgames scale deployment/{GATEWAY} --replicas=3")]

    codigo = correr_protegido(carpeta, meta, cuerpo, limpieza)
    print("\nInforme:", informe(carpeta))
    return codigo


def copiar_evidencia(origen, carpeta, meta):
    """Copia los resúmenes (no las muestras crudas de k6) para que el informe se pueda rehacer."""
    meta["evidencia"] = str(origen.relative_to(ROOT) if origen.is_relative_to(ROOT) else origen)
    for nombre in ("experiment.json", "comparison.json", "restored.json"):
        if (origen / nombre).exists():
            shutil.copy(origen / nombre, carpeta / nombre)
    for ensayo_dir in sorted(origen.glob("trial-*")):
        destino = carpeta / "ensayos" / ensayo_dir.name
        destino.mkdir(parents=True, exist_ok=True)
        for nombre in ("trial.json", "summary.json"):
            if (ensayo_dir / nombre).exists():
                shutil.copy(ensayo_dir / nombre, destino / nombre)
    guardar(carpeta, meta)


# ---------------------------------------------------------------- análisis

def leer_ensayos(carpeta):
    lista = []
    for d in sorted((carpeta / "ensayos").glob("trial-*")):
        trial, resumen = cargar(d / "trial.json"), cargar(d / "summary.json")
        if trial and resumen:
            lista.append({"nombre": d.name, **trial, "r": resumen})
    return lista


def tratamiento(e):
    return f"{MODOS.get(e['mode'], e['mode'])}, {e['rate_per_second']}/s"


def agrupar(ensayos):
    grupos = {}
    for e in ensayos:
        grupos.setdefault(tratamiento(e), {}).setdefault(e["replicas"], []).append(e)
    return grupos


def media(valores):
    valores = [v for v in valores if v is not None]
    return sum(valores) / len(valores) if valores else None


def criterios(ensayos):
    if not ensayos:
        return [("Sin ensayos terminados", "Sin datos", "—")]
    tres = [e for e in ensayos if e["replicas"] == 3 and e["r"]["distribution"]["attribution_valid"]]
    repartidos = [e for e in tres if all(v["count"] > 0 for v in e["r"]["distribution"]["per_pod"].values())]
    estables = [e for e in ensayos if e["r"]["network"].get("classification") == "stable"]
    errores_estables = sum(sum(e["r"]["failure_outcomes"].values()) for e in estables)
    grupos = agrupar(ensayos)

    def por_tratamiento(valor, formato):
        partes = []
        for nombre, g in grupos.items():
            uno, tres_ = media([valor(e) for e in g.get(1, [])]), media([valor(e) for e in g.get(3, [])])
            partes.append(f"{nombre}: 1 → {formato(uno)}, 3 → {formato(tres_)}")
        return " · ".join(partes)

    fmt_ms = lambda v: "—" if v is None else f"{v:.0f} ms"
    validos = sum(e["r"]["valid_measurement"] for e in ensayos)
    return [
        ("Con 3 réplicas, cada réplica lista atendió solicitudes", veredicto(len(repartidos) == len(tres), bool(tres)),
         f"{len(repartidos)} de {len(tres)} ensayos con atribución válida tuvieron tráfico en las 3"),
        ("Tasa completada frente a la ofrecida (se compara 1 y 3 réplicas)", "Medido",
         por_tratamiento(lambda e: e["r"]["successful_per_second"], lambda v: "—" if v is None else f"{v:.1f}/s")),
        ("Latencia p95 (se compara 1 y 3 réplicas)", "Medido",
         por_tratamiento(lambda e: e["r"]["http_wall_ms"]["p95"], fmt_ms)),
        ("Cero errores fuera de los ensayos con red inestable", veredicto(errores_estables == 0, bool(estables)),
         f"{errores_estables} errores en {len(estables)} ensayos con red estable"),
        ("CPU del gateway (suma de sus Pods, media)", "Medido",
         por_tratamiento(lambda e: e["r"]["resources"]["usage"].get("gateway_total", {}).get("mean_cpu_cores"),
                         lambda v: "—" if v is None else f"{v * 1000:.0f} m")),
        ("Ensayos válidos según el ejecutor", "Medido",
         f"{validos} de {len(ensayos)} válidos · {len(estables)} con red estable (pérdida ≤ 2 % y RTT < 6 s)"),
    ]


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    experimento = cargar(carpeta / "experiment.json") or {}
    ensayos = leer_ensayos(carpeta)
    ruta = carpeta / "informe-balanceo.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Balanceo de carga en K3s · {fecha} UTC")
    encabezado(pdf, "Escenario de rendimiento PS1: Load Balancer",
               "InsightfulGames · Prototipo 4 · la misma carga con 1 y con 3 réplicas del gateway web", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entrada probada", f"{meta.get('origen', '')} (WAF → reverse proxy → Service del gateway)"],
                   fila_imagenes(meta),
                   ["Generador", f"{experimento.get('k6_version', 'k6')} en PC-A · sonda de red: {meta.get('sonda')}"],
                   ["Plan", ("versión rápida: 30/s reutilizando y 10/s con conexión nueva, 60 s" if meta.get("rapido")
                             else "10 y 30/s reutilizando, 10/s con conexión nueva, 90 s") + ", orden 1 → 3 → 3 → 1"],
               ], meta)
    if meta.get("aviso"):
        pdf.texto(f"Aviso del ejecutor: {meta['aviso']}", size=8.5, color=SUAVE)
    tabla_escenario(pdf, [
        ("Fuente", "Jugadores autenticados; la carga la genera k6 desde PC-A."),
        ("Estímulo", "Tasa de llegada constante de solicitudes HTTP (perfil, estadísticas e historial) reutilizando "
                     "conexiones y abriendo una conexión por solicitud."),
        ("Artefacto", "Deployment API GATEWAY (WEB) detrás de su Service, alcanzado por el WAF y el reverse proxy. "
                      "Sin el patrón: 1 réplica. Con el patrón: 3 réplicas, una por nodo."),
        ("Entorno", "Operación normal en el clúster K3s sobre Tailscale; la misma carga en el orden 1 → 3 → 3 → 1."),
        ("Respuesta", "El Service reparte las conexiones nuevas entre las réplicas listas y se responde cada solicitud."),
        ("Medida", "Tasa completada frente a la ofrecida, latencia p50/p95/p99, errores, reparto por Pod y CPU/memoria "
                   "por Pod, comparados entre 1 y 3 réplicas."),
    ])
    tabla_criterios(pdf, criterios(ensayos))

    grupos = agrupar(ensayos)
    nombres = list(grupos)
    pdf.bloque("Latencia por tratamiento", 3.1, "Barras: p95 (media de los dos ensayos de cada condición). "
                                                "Marcas: p50 (círculo) y p99 (raya). Tiempo de pared de la solicitud.")
    ax = pdf.ejes(3.1, arriba=0.4)[0]
    estilo(ax)
    if not ensayos:
        sin_datos(ax)
    else:
        for desplazamiento, replicas, color in ((-0.18, 1, GRIS), (0.18, 3, AZUL)):
            for i, nombre in enumerate(nombres):
                g = grupos[nombre].get(replicas, [])
                p50, p95, p99 = (media([e["r"]["http_wall_ms"][p] for e in g]) for p in ("p50", "p95", "p99"))
                if p95 is None:
                    continue
                ax.bar(i + desplazamiento, p95, width=0.34, color=color)
                ax.scatter([i + desplazamiento], [p50], color="white", edgecolors=TINTA, s=14, zorder=3)
                ax.scatter([i + desplazamiento], [p99], color=TINTA, marker="_", s=120, zorder=3)
                ax.text(i + desplazamiento, p95, f"{p95:.0f}", ha="center", va="bottom", size=7, color=TINTA)
        ax.set_xticks(range(len(nombres)), nombres, size=8)
        ax.set_ylabel("ms", size=8, color=SUAVE)
        leyenda(ax, [("1 réplica", GRIS), ("3 réplicas", AZUL)])

    tres = [e for e in ensayos if e["replicas"] == 3]
    alto = max(1.6, 0.36 * len(tres) + 1.0)
    pdf.bloque("Reparto de solicitudes entre las réplicas", alto,
               "Ensayos con 3 réplicas: parte de las solicitudes que atendió cada Pod, según las marcas que deja "
               "cada gateway en su registro.")
    ax = pdf.ejes(alto, izquierda=1.9, arriba=0.4)[0]
    estilo(ax, rejilla="x")
    if not tres:
        sin_datos(ax)
    else:
        colores = [AZUL, NARANJA, VERDE, MORADO, CELESTE]
        for fila, e in enumerate(tres):
            izquierda = 0
            for n, (pod, v) in enumerate(sorted(e["r"]["distribution"]["per_pod"].items())):
                parte = v["share"] or 0
                ax.barh(fila, parte, left=izquierda, color=colores[n % len(colores)], height=0.6)
                if parte > 0.08:
                    ax.text(izquierda + parte / 2, fila, f"{parte:.0%}", ha="center", va="center", size=7,
                            color="white")
                izquierda += parte
        ax.set_yticks(range(len(tres)), [f"{tratamiento(e)} ({e['nombre'][6:8]})" for e in tres], size=7.5)
        ax.invert_yaxis()
        ax.set_xlim(0, 1)
        ax.xaxis.set_major_formatter(lambda x, _: f"{x:.0%}")

    filas = [["Ensayo", "Rép.", "Compl./s", "p50", "p95", "p99", "Err.", "Omit.", "CPU", "Red", "Válido"]]
    for e in ensayos:
        r = e["r"]
        cpu = r["resources"]["usage"].get("gateway_total", {}).get("mean_cpu_cores")
        red = r["network"]
        filas.append([f"{e['nombre'][6:8]} · {tratamiento(e)}", str(e["replicas"]),
                      f"{r['successful_per_second']:.1f} de {e['rate_per_second']}",
                      *(f"{r['http_wall_ms'][p]:.0f}" if r["http_wall_ms"][p] is not None else "—"
                        for p in ("p50", "p95", "p99")),
                      str(sum(r["failure_outcomes"].values())), str(int(r["dropped"])),
                      "—" if cpu is None else f"{cpu * 1000:.0f} m",
                      {"stable": "estable", "unstable": "inestable"}.get(red.get("classification"), "?")
                      + (f" ({red['loss_pct']:.0f} %)" if red.get("loss_pct") else ""),
                      "sí" if r["valid_measurement"] else "no"])
    anchos = [0.25, 0.06, 0.11, 0.06, 0.06, 0.06, 0.06, 0.07, 0.08, 0.11, 0.08]
    pdf.bloque("Ensayos", pdf.alto_tabla(filas, anchos, size=7), "Rép.: réplicas. Compl./s: completadas por "
                                                                  "segundo frente a las ofrecidas. Latencias en ms. "
                                                                  "Err.: errores. Omit.: iteraciones que k6 omitió. "
                                                                  "CPU: milinúcleos, suma de los Pods del gateway "
                                                                  "(media).")
    pdf.tabla(filas, anchos, size=7)

    notas(pdf, [
        "Un ensayo es inválido si cambian los Pods, k6 omite iteraciones o falta un dato; se marca red inestable si la "
        "pérdida entre PC-A y PC-B supera 2 % o el RTT llega a 6 s.",
        "Una conexión HTTP reutilizada sigue enviando al mismo Pod; por eso el protocolo mide también con una "
        "conexión nueva por solicitud.",
        f"Evidencia completa de k6 y del clúster: {meta.get('evidencia', '—')}.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


def opciones(cli):
    cli.add_argument("--rapido", action="store_true", help="30/s reutilizando y 10/s con conexión nueva, 60 s.")
    cli.add_argument("--ssh-pc-a", metavar="DESTINO", help="Destino SSH de PC-A si el script no corre allí.")


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe, opciones=opciones))
