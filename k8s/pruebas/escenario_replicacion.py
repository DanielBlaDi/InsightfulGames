#!/usr/bin/env python3
"""Escenario de confiabilidad RS1: replicación del gateway web, con y sin el patrón, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_replicacion.py

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Comprueba que el gateway web (api-gateway-component) tenga 3 réplicas listas y ningún HPA.
  3. Brazo con el patrón: con 3 réplicas, borra un Pod mientras un cliente consulta /api/health por el WAF
     cada 0,25 s y se registran los endpoints listos del Service cada 0,5 s.
  4. Brazo sin el patrón: escala a 1 réplica y borra ese único Pod con el mismo cliente.
  5. Siempre vuelve a las réplicas originales, aunque algo falle o se interrumpa con Ctrl+C.
  6. Escribe out/replicacion/<fecha>/informe-replicacion.pdf con gráficas y resultados.

No pide cuentas: /api/health no requiere sesión. Tarda unos 3 minutos.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/replicacion/<fecha>
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import random
import threading
import time

from escenarios_comun import (
    AZUL, GRIS, ROJO, SUAVE, TINTA, VERDE, Kube, Pdf, ahora, cargar, contexto_activo, correr_protegido,
    encabezado, endpoints_listos, estilo, fila_fecha, fila_imagenes, guardar, host_de, imagenes_de, leyenda,
    notas, nueva_carpeta, origen_del_cluster, pct, peticion, pod_listo, principal, seg, sin_datos,
    tabla_criterios, tabla_escenario, veredicto, confirmar,
)

DESPLIEGUE = SERVICIO = "api-gateway-component"
SELECTOR = f"app.kubernetes.io/name={DESPLIEGUE}"
INTERVALO = 0.25      # una consulta de salud cada 0,25 s
OBSERVACION = 0.5     # endpoints listos cada 0,5 s
BASE_S = 10           # tráfico antes de borrar el Pod
DESPUES_S = 15        # tráfico después de recuperar las réplicas
LIMITE_S = 180
BRAZOS = (("con", 3, "Con el patrón (3 réplicas)"), ("sin", 1, "Sin el patrón (1 réplica)"))


# ---------------------------------------------------------------- ensayo

def pods(k):
    return k.json("get", "pods", "-l", SELECTOR)["items"]


def escalar(k, replicas):
    k("scale", f"deployment/{DESPLIEGUE}", f"--replicas={replicas}")
    limite = time.monotonic() + 270
    while True:
        lista = pods(k)
        if (len(lista) == replicas and all(pod_listo(p) for p in lista)
                and len(endpoints_listos(k, SERVICIO)) == replicas):
            return
        if time.monotonic() > limite:
            raise RuntimeError(f"El gateway no quedó con {replicas} réplicas listas")
        time.sleep(2)


class Registro:
    """Cliente por la entrada pública y observador de endpoints, en hilos, hasta que se detiene."""

    def __init__(self, k, host):
        self.k, self.host = k, host
        self.alto = threading.Event()
        self.consultas, self.endpoints = [], []

    def consultar(self):
        t = time.time()
        r = peticion(self.host, 30443, "GET", "/api/health", timeout=5)
        self.consultas.append({"t": t, "s": round(r["s"], 4), "estado": r["estado"], "error": r["error"]})

    def cliente(self):
        with ThreadPoolExecutor(max_workers=12) as hilos:
            siguiente = time.monotonic()
            while not self.alto.is_set():
                hilos.submit(self.consultar)
                siguiente += INTERVALO
                self.alto.wait(max(0, siguiente - time.monotonic()))

    def observador(self):
        while not self.alto.is_set():
            t = time.time()
            try:
                listos = endpoints_listos(self.k, SERVICIO)
                vivos = [{"pod": p["metadata"]["name"], "nodo": p["spec"].get("nodeName"), "listo": pod_listo(p),
                          "terminando": bool(p["metadata"].get("deletionTimestamp"))} for p in pods(self.k)]
                self.endpoints.append({"t": t, "listos": listos, "pods": vivos})
            except Exception as error:
                self.endpoints.append({"t": t, "error": str(error)[:200]})
            self.alto.wait(max(0, OBSERVACION - (time.time() - t)))

    def __enter__(self):
        self.hilos = [threading.Thread(target=self.cliente, daemon=True),
                      threading.Thread(target=self.observador, daemon=True)]
        for h in self.hilos:
            h.start()
        return self

    def __exit__(self, *_):
        self.alto.set()
        for h in self.hilos:
            h.join(timeout=30)

    def ultimos_listos(self):
        return next((e["listos"] for e in reversed(self.endpoints) if "listos" in e), None)


def correr_brazo(k, brazo, replicas, host, carpeta, meta):
    print(f"\n== Brazo {brazo} el patrón: {replicas} réplica(s)")
    info = meta["brazos"][brazo] = {"replicas": replicas}
    escalar(k, replicas)
    time.sleep(5)
    antes = pods(k)
    victima = random.choice(sorted(p["metadata"]["name"] for p in antes))
    info.update(victima=victima, nodo_victima=next(p["spec"].get("nodeName") for p in antes
                                                    if p["metadata"]["name"] == victima),
                pods_antes=sorted(p["metadata"]["name"] for p in antes), inicio=time.time())
    guardar(carpeta, meta)
    with Registro(k, host) as registro:
        try:
            time.sleep(BASE_S)
            print(f"  Borrando {victima} ({info['nodo_victima']})...")
            info["borrado"] = time.time()
            k("delete", "pod", victima, "--wait=false")
            guardar(carpeta, meta)
            limite = time.monotonic() + LIMITE_S
            while True:
                listos = registro.ultimos_listos() or []
                if len(listos) == replicas and victima not in listos and set(listos) - set(info["pods_antes"]):
                    info["recuperado"] = time.time()
                    break
                if time.monotonic() > limite:
                    raise RuntimeError(f"No volvieron {replicas} endpoints listos en {LIMITE_S} s")
                time.sleep(0.25)
            print(f"  {replicas} endpoint(s) listos otra vez a los {info['recuperado'] - info['borrado']:.1f} s.")
            time.sleep(DESPUES_S)
        finally:
            info["fin"] = time.time()
            # Si el brazo falla, el informe conserva lo medido hasta ahí.
            guardar(carpeta, {"consultas": list(registro.consultas), "endpoints": list(registro.endpoints)},
                    f"{brazo}-registro.json")
    nuevos = [p for p in pods(k) if p["metadata"]["name"] not in info["pods_antes"]]
    info["sustitutos"] = [{"pod": p["metadata"]["name"], "nodo": p["spec"].get("nodeName")} for p in nuevos]
    guardar(carpeta, {"consultas": registro.consultas, "endpoints": registro.endpoints}, f"{brazo}-registro.json")
    guardar(carpeta, meta)


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    despliegue = k.json("get", "deployment", DESPLIEGUE)
    originales = despliegue["spec"].get("replicas", 1)
    if originales != 3 or despliegue["status"].get("readyReplicas") != 3:
        raise SystemExit("El gateway web debe empezar con 3 réplicas listas.")
    if any(h["spec"]["scaleTargetRef"]["name"] == DESPLIEGUE for h in k.json("get", "hpa")["items"]):
        raise SystemExit("Un HPA controla las réplicas del gateway: el ensayo no puede escalarlo.")
    imagenes = imagenes_de(k, [DESPLIEGUE])
    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    confirmar(args, "El ensayo borra un Pod del gateway web dos veces y lo deja un minuto con una sola réplica; "
                    "durante ese minuto la entrada web falla unos segundos.")

    carpeta = nueva_carpeta("replicacion")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes,
            "replicas_originales": originales, "brazos": {}}
    guardar(carpeta, meta)

    def cuerpo():
        for brazo, replicas, _ in BRAZOS:
            correr_brazo(k, brazo, replicas, host_de(origen), carpeta, meta)

    def limpieza():
        print(f"\nDevolviendo el gateway web a {originales} réplicas...")
        try:
            escalar(k, originales)
            return [f"El gateway web volvió a {originales} réplicas listas."]
        except Exception as error:
            return [f"No se pudo restaurar ({error}). Use: kubectl -n insightfulgames scale "
                    f"deployment/{DESPLIEGUE} --replicas={originales}"]

    codigo = correr_protegido(carpeta, meta, cuerpo, limpieza)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def resumir(info, registro):
    if not registro or not info.get("borrado"):
        return None
    borrado = info["borrado"]
    fin_falla = info.get("recuperado") or info.get("fin") or borrado
    consultas = sorted(registro["consultas"], key=lambda c: c["t"])
    endpoints = [e for e in registro["endpoints"] if "listos" in e]
    en_falla = [len(e["listos"]) for e in endpoints if borrado <= e["t"] <= fin_falla]
    sin_endpoints = sum(OBSERVACION for e in endpoints if borrado <= e["t"] <= fin_falla and not e["listos"])
    desde = [c for c in consultas if c["t"] >= borrado]
    fallos = [c for c in desde if c["estado"] != 200]
    primera_falla = fallos[0]["t"] if fallos else None
    restablecido = next((c["t"] + c["s"] for c in desde if primera_falla and c["t"] > fallos[-1]["t"]
                         and c["estado"] == 200), None)
    return {
        "consultas": len(consultas), "ok": sum(c["estado"] == 200 for c in consultas),
        "desde_borrado": len(desde), "fallos": len(fallos),
        "estados_fallo": sorted({str(c["estado"] or c["error"].split(":")[0]) for c in fallos}),
        "min_listos": min(en_falla) if en_falla else None,
        "recuperacion": (info["recuperado"] - borrado) if info.get("recuperado") else None,
        "sin_endpoints": sin_endpoints,
        "interrupcion": (fallos[-1]["t"] - primera_falla + INTERVALO) if fallos else 0.0,
        "restablecido": (restablecido - borrado) if restablecido else None,
    }


def criterios(res):
    con, sin = res.get("con"), res.get("sin")
    return [
        ("Con el patrón, quedaron al menos 2 endpoints listos durante toda la sustitución",
         veredicto(con and con["min_listos"] is not None and con["min_listos"] >= 2, bool(con)),
         f"mínimo observado: {con['min_listos']}" if con else "—"),
        ("Con el patrón, el tercer endpoint volvió a estar listo sin intervención",
         veredicto(con and con["recuperacion"] is not None, bool(con)),
         f"a los {seg(con['recuperacion'])} del borrado" if con else "—"),
        ("Con el patrón, consultas de salud exitosas desde el borrado (se reporta)",
         "Medido" if con else "Sin datos",
         pct(con["desde_borrado"] - con["fallos"], con["desde_borrado"]) if con else "—"),
        ("Sin el patrón, el mismo fallo dejó el servicio sin endpoints y los clientes recibieron errores",
         veredicto(sin and sin["fallos"] > 0, bool(sin)),
         (f"{sin['fallos']} consultas fallidas · {seg(sin['interrupcion'])} de interrupción · "
          f"{seg(sin['sin_endpoints'])} sin endpoints listos") if sin else "—"),
        ("La replicación redujo los errores frente a una sola réplica",
         veredicto(con and sin and con["fallos"] < sin["fallos"], bool(con and sin)),
         f"con el patrón: {con['fallos']} · sin el patrón: {sin['fallos']}" if con and sin else "—"),
    ]


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    registros = {b: cargar(carpeta / f"{b}-registro.json") for b, _, _ in BRAZOS}
    res = {b: resumir(meta["brazos"].get(b, {}), registros[b]) for b, _, _ in BRAZOS}
    ruta = carpeta / "informe-replicacion.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Replicación en K3s · {fecha} UTC")
    encabezado(pdf, "Escenario de confiabilidad RS1: Replicación",
               "InsightfulGames · Prototipo 4 · ensayo en el clúster K3s, con y sin el patrón", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entrada probada", f"{meta.get('origen', '')}/api/health, a través del WAF y el reverse proxy"],
                   fila_imagenes(meta),
                   ["Réplicas originales", str(meta.get("replicas_originales", "—"))],
               ], meta)
    tabla_escenario(pdf, [
        ("Fuente", "Falla interna: un Pod del gateway web se cae o se borra."),
        ("Estímulo", "Se borra un Pod de API GATEWAY (WEB) mientras un cliente consulta /api/health por el WAF "
                     "cada 0,25 s."),
        ("Artefacto", "Deployment api-gateway-component detrás de su Service. Con el patrón: 3 réplicas activas. "
                      "Sin el patrón: 1 réplica."),
        ("Entorno", "Operación normal en K3s con las réplicas listas."),
        ("Respuesta", "El Service deja de enviar conexiones al Pod borrado, las demás réplicas responden y "
                      "Kubernetes crea un sustituto que recibe tráfico solo cuando pasa su readiness."),
        ("Medida", "Endpoints listos durante la sustitución (≥ 2), tiempo hasta el tercer endpoint listo y "
                   "consultas exitosas, comparados con una sola réplica."),
    ])
    tabla_criterios(pdf, criterios(res))

    filas = [["Brazo", "Pod borrado (nodo)", "Sustituto (nodo)", "Endpoints listos (mín.)", "Sustituto listo a los",
              "Consultas desde el borrado", "Fallidas", "Tiempo con fallos"]]
    for brazo, _, nombre in BRAZOS:
        info, r = meta["brazos"].get(brazo, {}), res[brazo]
        sustitutos = ", ".join(f"{s['pod'].rsplit('-', 1)[-1]} ({s['nodo']})" for s in info.get("sustitutos", []))
        filas.append([nombre, f"{info.get('victima', '—').rsplit('-', 1)[-1]} ({info.get('nodo_victima', '—')})",
                      sustitutos or "—", str(r["min_listos"]) if r else "—", seg(r["recuperacion"]) if r else "—",
                      str(r["desde_borrado"]) if r else "—", str(r["fallos"]) if r else "—",
                      seg(r["interrupcion"]) if r else "—"])
    anchos = [0.14, 0.14, 0.14, 0.12, 0.12, 0.12, 0.09, 0.13]
    pdf.bloque("Mediciones por brazo", pdf.alto_tabla(filas, anchos, size=7.8))
    pdf.tabla(filas, anchos, size=7.8)

    for brazo, replicas, nombre in BRAZOS:
        info, registro = meta["brazos"].get(brazo, {}), registros[brazo]
        pdf.bloque(nombre, 4.2, "Arriba, endpoints listos del Service. Abajo, consultas de salud por segundo: "
                                 "verde, respondidas (200); rojo, fallidas. La línea negra marca el borrado del Pod "
                                 "y la gris, el momento en que vuelven todas las réplicas.")
        arriba, abajo = pdf.ejes(4.2, filas=2, separacion=0.35, arriba=0.35)
        for ax in (arriba, abajo):
            estilo(ax)
        if not registro or not info.get("borrado"):
            sin_datos(arriba, "Sin datos de este brazo")
            sin_datos(abajo)
            continue
        t0 = info["borrado"]
        puntos = [(e["t"] - t0, len(e["listos"])) for e in registro["endpoints"] if "listos" in e]
        if puntos:
            arriba.step([x for x, _ in puntos], [y for _, y in puntos], where="post", color=AZUL, linewidth=1.6)
        arriba.set_ylim(-0.2, 3.4)
        arriba.set_yticks(range(0, 4))
        arriba.set_ylabel("Endpoints listos", size=8, color=SUAVE)
        segundos = {}
        for c in registro["consultas"]:
            s = int((c["t"] - t0) // 1)
            ok, mal = segundos.get(s, (0, 0))
            segundos[s] = (ok + (c["estado"] == 200), mal + (c["estado"] != 200))
        xs = sorted(segundos)
        abajo.bar(xs, [segundos[x][0] for x in xs], width=0.9, color=VERDE, align="edge")
        abajo.bar(xs, [segundos[x][1] for x in xs], bottom=[segundos[x][0] for x in xs], width=0.9, color=ROJO,
                  align="edge")
        abajo.set_ylabel("Consultas por segundo", size=8, color=SUAVE)
        abajo.set_xlabel("Segundos desde el borrado del Pod", size=8, color=SUAVE)
        for ax in (arriba, abajo):
            ax.axvline(0, color=TINTA, linewidth=0.9)
            if info.get("recuperado"):
                ax.axvline(info["recuperado"] - t0, color=GRIS, linewidth=0.9, linestyle="--")
            ax.set_xlim(min([x for x, _ in puntos] + xs + [0]) - 0.5, max([x for x, _ in puntos] + xs + [1]) + 1)
        leyenda(arriba, [("endpoints listos", AZUL), ("200", VERDE), ("fallida", ROJO)])

    notas(pdf, [
        "Ambos brazos usan el mismo cliente, la misma entrada y el mismo fallo: kubectl delete pod (apagado "
        "ordenado) de un Pod elegido al azar.",
        "El reverse proxy abre una conexión nueva hacia el Service en cada petición, así que kube-proxy reparte "
        "cada consulta entre los endpoints listos.",
        "La interrupción va de la primera a la última consulta fallida después del borrado.",
        "El mismo mecanismo protege a Game Logic, Botcito Juego y Botcito Análisis, que también tienen 3 réplicas.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe))
