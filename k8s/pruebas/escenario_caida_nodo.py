#!/usr/bin/env python3
"""Escenario de confiabilidad RS3: pérdida de un nodo del clúster K3s, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_caida_nodo.py [--nodo pc-b] [--minutos 8]

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Comprueba que todos los nodos estén Ready y elige un nodo agente (nunca el plano de control, PC-A).
  3. Pide el usuario y la clave de una cuenta de prueba para consultar Game Logic y Profile/Stats.
  4. Línea base de 20 s. Después le pide que DESCONECTE el nodo a mano (en ese equipo: sudo tailscale down,
     o apagarlo) y que presione Enter. Mide durante --minutos (8 por defecto): nodos, Pods listos de cada
     carga, Pods del nodo perdido, el PRIMARY de cada replica set de MongoDB y la entrada pública.
  5. Le pide que RECONECTE el nodo (sudo tailscale up) y espera a que vuelva a Ready.
  6. Escribe out/caida-nodo/<fecha>/informe-caida-nodo.pdf con gráficas y resultados.

Kubernetes recrea los Pods de un nodo perdido a los 300 s (Single Player y Multiplayer a los 30 s), así que el
ensayo dura unos 10 minutos. Úselo cuando nadie más esté usando el clúster.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/caida-nodo/<fecha>
"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time

from escenarios_comun import (
    AZUL, GRIS, NARANJA, ROJO, SUAVE, TINTA, VERDE, MORADO, CELESTE, Kube, Pdf, ahora, cargar, carpeta_privada,
    confirmar, contexto_activo, correr_protegido, crear_sesion, encabezado, estilo, fila_fecha, guardar,
    host_de, leer_token, nodos, notas, nueva_carpeta, origen_del_cluster, pct, peticion, pod_listo,
    principal, seg, sin_datos, tabla_criterios, tabla_escenario, veredicto,
)

REPLICADOS = ["api-gateway-component", "game-logic-component", "botcito-component", "botcito-analysis-component"]
CONJUNTOS = ["mongo", "mongo-analysis"]
RUTAS = (("/api/health", "Gateway web", None), ("/api/games?limit=1", "Game Logic", "items"),
         ("/api/profile/me", "Profile/Stats", "userId"))
INTERVALO_CLIENTE = 0.5
INTERVALO_ESTADO = 3
INTERVALO_MONGO = 15
BASE_S = 20
ELECCION_S = 30


# ---------------------------------------------------------------- observación

def carga_de(pod):
    """Deployment o StatefulSet dueño del Pod."""
    ref = (pod["metadata"].get("ownerReferences") or [{}])[0]
    nombre = ref.get("name", "")
    return nombre.rsplit("-", 1)[0] if ref.get("kind") == "ReplicaSet" else nombre

class Observador:
    def __init__(self, k, host, token, nodo):
        self.k, self.host, self.token, self.nodo = k, host, token, nodo
        self.alto = threading.Event()
        self.consultas, self.estados, self.mongo = [], [], []

    def consultar(self, ruta, clave):
        t = time.time()
        r = peticion(self.host, 30443, "GET", ruta, cabeceras={"Cookie": f"session={self.token}"}, timeout=8)
        ok = r["estado"] == 200
        if ok and clave:
            try:
                ok = clave in json.loads(r["cuerpo"])
            except ValueError:
                ok = False
        self.consultas.append({"t": t, "ruta": ruta, "estado": r["estado"], "ok": ok, "s": round(r["s"], 3)})

    def cliente(self):
        with ThreadPoolExecutor(max_workers=12) as hilos:
            siguiente, n = time.monotonic(), 0
            while not self.alto.is_set():
                ruta, _, clave = RUTAS[n % len(RUTAS)]
                hilos.submit(self.consultar, ruta, clave)
                n += 1
                siguiente += INTERVALO_CLIENTE
                self.alto.wait(max(0, siguiente - time.monotonic()))

    def estado(self):
        t = time.time()
        muestra = {"t": t}
        try:
            muestra["nodos"] = {n["nombre"]: n["listo"] for n in nodos(self.k)}
            cargas = {}
            for tipo in ("deployments", "statefulsets"):
                for d in self.k.json("get", tipo)["items"]:
                    cargas[d["metadata"]["name"]] = [d["spec"].get("replicas", 1), d["status"].get("readyReplicas", 0)]
            muestra["cargas"] = cargas
            pods = self.k.json("get", "pods")["items"]
            muestra["en_nodo"] = [{"pod": p["metadata"]["name"], "listo": pod_listo(p),
                                   "terminando": bool(p["metadata"].get("deletionTimestamp"))}
                                  for p in pods if p["spec"].get("nodeName") == self.nodo]
            muestra["pods"] = {p["metadata"]["name"]: [p["spec"].get("nodeName"), pod_listo(p), carga_de(p)]
                               for p in pods}
        except Exception as error:
            muestra["error"] = str(error)[:200]
        self.estados.append(muestra)

    def primarios(self):
        t = time.time()
        fila = {"t": t}
        pods = self.estados[-1].get("pods", {}) if self.estados else {}
        for conjunto in CONJUNTOS:
            miembro = next((p for p, (nodo, listo, carga) in sorted(pods.items())
                            if carga == conjunto and nodo != self.nodo and listo), None)
            if not miembro:
                fila[conjunto] = {"error": "ningún miembro listo fuera del nodo perdido"}
                continue
            try:
                salida = self.k("exec", miembro, "-c", "mongo", "--", "mongosh", "--quiet", "--eval",
                                "JSON.stringify(db.hello())", timeout=20)
                hola = json.loads(salida.strip().splitlines()[-1])
                fila[conjunto] = {"miembro": miembro, "primary": hola.get("primary"),
                                  "miembros": len(hola.get("hosts", []))}
            except Exception as error:
                fila[conjunto] = {"miembro": miembro, "error": str(error)[:160]}
        self.mongo.append(fila)

    def bucle_estado(self):
        ultimo_mongo = 0
        while not self.alto.is_set():
            inicio = time.monotonic()
            self.estado()
            if time.monotonic() - ultimo_mongo >= INTERVALO_MONGO:
                self.primarios()
                ultimo_mongo = time.monotonic()
            self.alto.wait(max(0, INTERVALO_ESTADO - (time.monotonic() - inicio)))

    def __enter__(self):
        self.hilos = [threading.Thread(target=self.cliente, daemon=True),
                      threading.Thread(target=self.bucle_estado, daemon=True)]
        for h in self.hilos:
            h.start()
        return self

    def __exit__(self, *_):
        self.alto.set()
        for h in self.hilos:
            h.join(timeout=60)

    def nodo_listo(self):
        for e in reversed(self.estados):
            if "nodos" in e:
                return e["nodos"].get(self.nodo)
        return None


def esperar(condicion, segundos, paso=2):
    limite = time.monotonic() + segundos
    while time.monotonic() < limite:
        if condicion():
            return True
        time.sleep(paso)
    return False


# ---------------------------------------------------------------- ensayo

def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    lista = nodos(k)
    if not all(n["listo"] for n in lista):
        raise SystemExit("Todos los nodos deben estar Ready antes de empezar.")
    agentes = [n["nombre"] for n in lista if not n["plano_de_control"]]
    nodo = args.nodo or (sorted(agentes)[0] if agentes else None)
    if nodo not in agentes:
        raise SystemExit(f"Elija un nodo agente con --nodo ({', '.join(agentes) or 'no hay agentes'}). "
                         "El plano de control (PC-A) queda fuera de este escenario.")
    pods = k.json("get", "pods", "-o", "wide")["items"]
    en_nodo = sorted(p["metadata"]["name"] for p in pods if p["spec"].get("nodeName") == nodo)
    print(f"Contexto: {contexto}\nEntrada:  {origen}\nNodos: "
          + ", ".join(f"{n['nombre']} ({'plano de control' if n['plano_de_control'] else 'agente'})" for n in lista))
    print(f"\nNodo a desconectar: {nodo}. Pods allí ({len(en_nodo)}):\n  " + "\n  ".join(en_nodo))
    confirmar(args, f"Durante unos 10 minutos {nodo} estará desconectado. Usted lo desconecta y lo reconecta a mano "
                    "cuando el script lo pida.")

    carpeta = nueva_carpeta("caida-nodo")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "nodo": nodo,
            "nodos": lista, "pods_en_nodo": en_nodo, "minutos": args.minutos,
            "deseados": {}, "eventos": {}}
    guardar(carpeta, meta)
    observador = None

    def cuerpo():
        nonlocal observador
        with carpeta_privada("ig-nodo-") as privado:
            crear_sesion(origen, privado / "sesion.json", "Cuenta de prueba")
            token = leer_token(privado / "sesion.json")
        ev = meta["eventos"]
        with Observador(k, host_de(origen), token, nodo) as observador:
            try:
                print(f"\nLínea base de {BASE_S} s...")
                time.sleep(BASE_S)
                input(f"\n>>> Desconecte {nodo} AHORA: en ese equipo ejecute «sudo tailscale down» (o apáguelo).\n"
                      ">>> Presione Enter justo después de hacerlo... ")
                ev["corte"] = time.time()
                guardar(carpeta, meta)
                print("Esperando a que el plano de control marque el nodo como NotReady...")
                if esperar(lambda: observador.nodo_listo() is False, 240):
                    ev["no_listo"] = time.time()
                    print(f"  {nodo} NotReady a los {ev['no_listo'] - ev['corte']:.0f} s.")
                else:
                    print(f"  {nodo} sigue Ready: ¿se desconectó de verdad?")
                guardar(carpeta, meta)
                fin = ev["corte"] + 60 * args.minutos
                print(f"Midiendo hasta {args.minutos} min después del corte (los Pods se recrean a los 300 s)...")
                while time.time() < fin:
                    time.sleep(30)
                    print(f"  ... {int((time.time() - ev['corte']) // 60)} min {int(time.time() - ev['corte']) % 60:02d} s")
                input(f"\n>>> Reconecte {nodo}: ejecute «sudo tailscale up» (o enciéndalo). Presione Enter después... ")
                ev["reconexion"] = time.time()
                guardar(carpeta, meta)
                print("Esperando a que el nodo vuelva a Ready...")
                if esperar(lambda: observador.nodo_listo() is True, 600):
                    ev["listo_otra_vez"] = time.time()
                    print(f"  {nodo} Ready a los {ev['listo_otra_vez'] - ev['reconexion']:.0f} s.")
                    time.sleep(30)
            finally:
                ev["fin"] = time.time()
        guardar(carpeta, {"consultas": observador.consultas, "estados": observador.estados,
                          "mongo": observador.mongo}, "registro.json")

    def limpieza():
        lista_final = nodos(k)
        listo = next((n["listo"] for n in lista_final if n["nombre"] == nodo), None)
        if observador and not (carpeta / "registro.json").exists():
            guardar(carpeta, {"consultas": observador.consultas, "estados": observador.estados,
                              "mongo": observador.mongo}, "registro.json")
        if listo:
            return [f"{nodo} está Ready. Los Pods recreados en otros nodos se quedan allí hasta el próximo despliegue."]
        return [f"{nodo} NO está Ready: reconéctelo con «sudo tailscale up» en ese equipo y revise "
                "kubectl get nodes."]

    codigo = correr_protegido(carpeta, meta, cuerpo, limpieza)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def resumir(meta, registro):
    ev = meta.get("eventos", {})
    if not registro or not ev.get("corte"):
        return None
    corte = ev["corte"]
    vuelta = ev.get("listo_otra_vez") or ev.get("reconexion") or ev.get("fin") or corte
    estados = [e for e in registro["estados"] if "cargas" in e]
    durante = [e for e in estados if corte <= e["t"] <= vuelta]
    antes = [e for e in estados if e["t"] < corte]
    base = antes[-1] if antes else (estados[0] if estados else None)
    cargas = {}
    for nombre in sorted(base["cargas"] if base else []):
        deseadas = base["cargas"][nombre][0]
        listas = [e["cargas"].get(nombre, [deseadas, 0])[1] for e in durante]
        en_nodo = sum(1 for n, _, c in base.get("pods", {}).values() if n == meta["nodo"] and c == nombre)
        bajo = [e["t"] for e in durante if e["cargas"].get(nombre, [0, 0])[1] < deseadas]
        recupera = None
        if bajo:
            recupera = next((e["t"] - corte for e in durante if e["t"] > bajo[0]
                             and e["cargas"].get(nombre, [0, 0])[1] >= deseadas), None)
        cargas[nombre] = {"deseadas": deseadas, "min_listas": min(listas) if listas else None,
                          "en_nodo": en_nodo, "recuperacion": recupera, "bajo": bool(bajo)}
    rutas = {}
    for ruta, nombre, _ in RUTAS:
        todas = [c for c in registro["consultas"] if c["ruta"] == ruta and corte <= c["t"] <= vuelta]
        rutas[ruta] = {"nombre": nombre, "n": len(todas), "ok": sum(c["ok"] for c in todas)}
    mongo = {c: [{**f.get(c, {}), "t": f["t"] - corte} for f in registro["mongo"] if corte <= f["t"] <= vuelta]
             for c in CONJUNTOS}
    return {"cargas": cargas, "rutas": rutas, "mongo": mongo,
            "no_listo": (ev["no_listo"] - corte) if ev.get("no_listo") else None,
            "vuelta": (ev["listo_otra_vez"] - ev["reconexion"]) if ev.get("listo_otra_vez") else None}


def criterios(res):
    if not res:
        return [("Sin datos del corte", "Sin datos", "El ensayo terminó antes de desconectar el nodo.")]
    rutas, cargas = res["rutas"], res["cargas"]
    health = rutas["/api/health"]
    replicados = {n: c for n, c in cargas.items() if n in REPLICADOS}
    movidas = [c["recuperacion"] for c in cargas.values() if c["en_nodo"] and c["recuperacion"] is not None]
    # Si el PRIMARY estaba en el nodo perdido hay una elección (unos 10-12 s): se exige PRIMARY desde ELECCION_S.
    primarios = {}
    for c, filas in res["mongo"].items():
        tras = [f for f in filas if f["t"] >= ELECCION_S]
        sin = [f["t"] for f in filas if not f.get("primary")]
        primarios[c] = (sum(bool(f.get("primary")) for f in tras), len(tras), max(sin) if sin else None)
    return [
        ("El plano de control detectó la pérdida (nodo NotReady por falta de latidos)",
         veredicto(res["no_listo"] is not None), f"a los {seg(res['no_listo'], 0)} del corte"),
        ("La aplicación siguió accesible por la entrada pública durante la falla (/api/health)",
         veredicto(health["n"] > 0 and health["ok"] / health["n"] >= 0.95, health["n"] > 0),
         pct(health["ok"], health["n"])),
        ("Cada carga replicada mantuvo al menos un Pod listo",
         veredicto(all(c["min_listas"] and c["min_listas"] >= 1 for c in replicados.values()), bool(replicados)),
         " · ".join(f"{n.replace('-component', '')}: mín. {c['min_listas']} de {c['deseadas']}"
                    for n, c in replicados.items())),
        (f"Cada replica set de MongoDB tuvo PRIMARY desde los {ELECCION_S} s del corte (tras una posible elección)",
         veredicto(all(n and p == n for p, n, _ in primarios.values()), any(n for _, n, _ in primarios.values())),
         " · ".join(f"{c}: {p} de {n} consultas con PRIMARY"
                    + (f"; sin PRIMARY hasta los {seg(ultimo, 0)}" if ultimo is not None else "; nunca sin PRIMARY")
                    for c, (p, n, ultimo) in primarios.items())),
        ("Tiempo hasta reprogramar los Pods del nodo perdido (se reporta)",
         "Medido" if movidas else "Sin datos",
         f"última carga completa a los {seg(max(movidas), 0)} del corte" if movidas else
         "ninguna carga del nodo volvió a sus réplicas dentro de la ventana"),
        ("Game Logic y Profile/Stats por la entrada (se reporta)", "Medido",
         " · ".join(f"{r['nombre']}: {pct(r['ok'], r['n'])}" for ruta, r in rutas.items() if ruta != "/api/health")),
    ]


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    registro = cargar(carpeta / "registro.json")
    res = resumir(meta, registro)
    ev = meta.get("eventos", {})
    ruta = carpeta / "informe-caida-nodo.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Pérdida de un nodo en K3s · {fecha} UTC")
    encabezado(pdf, "Escenario de confiabilidad RS3: pérdida de un nodo",
               "InsightfulGames · Prototipo 4 · ensayo en el clúster K3s sobre Tailscale", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Nodos", ", ".join(f"{n['nombre']} ({'plano de control' if n['plano_de_control'] else 'agente'})"
                                       for n in meta.get("nodos", []))],
                   ["Nodo desconectado", f"{meta.get('nodo')} · {len(meta.get('pods_en_nodo', []))} Pods allí al empezar"],
                   ["Entrada probada", f"{meta.get('origen', '')} (/api/health, /api/games, /api/profile/me)"],
               ], meta)
    tabla_escenario(pdf, [
        ("Fuente", "Falla de hardware o de red en un PC (apagado o pérdida de su enlace de Tailscale)."),
        ("Estímulo", f"El nodo {meta.get('nodo')} queda NotReady: se desconecta con «tailscale down»."),
        ("Artefacto", "Clúster K3s: PC-A (servidor y agente) y los agentes; Services, Deployments y StatefulSets."),
        ("Entorno", "Operación normal con las cargas replicadas repartidas, una por nodo."),
        ("Respuesta", "Los Services enrutan solo a los Pods de los otros nodos; cada replica set de MongoDB "
                      "conserva un PRIMARY con 2 de 3 miembros; los Pods del nodo perdido se recrean en otro."),
        ("Medida", "La aplicación sigue accesible; cada carga replicada conserva un Pod listo; MongoDB conserva "
                   "PRIMARY; se reporta el tiempo de reprogramación."),
    ])
    tabla_criterios(pdf, criterios(res))

    if res:
        filas = [["Carga", "Réplicas", "En el nodo perdido", "Mínimo listo en la falla", "Completa otra vez"]]
        orden = sorted(res["cargas"].items(), key=lambda x: (x[0] not in REPLICADOS, -x[1]["en_nodo"], x[0]))
        for nombre, c in orden:
            if not c["en_nodo"] and nombre not in REPLICADOS:
                continue
            filas.append([nombre, str(c["deseadas"]), str(c["en_nodo"]), str(c["min_listas"]),
                          seg(c["recuperacion"], 0) if c["recuperacion"] is not None
                          else ("sin cambio" if not c["bajo"] else "no, en la ventana")])
        anchos = [0.34, 0.12, 0.16, 0.2, 0.18]
        pdf.bloque("Cargas afectadas", pdf.alto_tabla(filas, anchos),
                   "Cargas replicadas y las que tenían un Pod en el nodo perdido. «Completa otra vez»: segundos "
                   "desde el corte hasta tener todas sus réplicas listas.")
        pdf.tabla(filas, anchos)

    pdf.bloque("Durante la falla", 5.6, "Arriba, Pods listos de las cargas replicadas. Abajo, consultas por la "
                                         "entrada pública por segundo: verde, correctas; rojo, fallidas. La franja "
                                         "roja va del corte a la reconexión; la línea gris marca el NotReady.")
    arriba, abajo = pdf.ejes(5.6, filas=2, separacion=0.45, arriba=0.45)
    for ax in (arriba, abajo):
        estilo(ax)
    if not registro or not ev.get("corte"):
        sin_datos(arriba, "Sin datos del corte")
        sin_datos(abajo)
    else:
        corte = ev["corte"]
        colores = [AZUL, NARANJA, VERDE, MORADO, CELESTE, ROJO]
        for color, nombre in zip(colores, REPLICADOS + ["mongo", "mongo-analysis"]):
            puntos = [((e["t"] - corte) / 60, e["cargas"][nombre][1]) for e in registro["estados"]
                      if "cargas" in e and nombre in e["cargas"]]
            if puntos:
                arriba.step([x for x, _ in puntos], [y for _, y in puntos], where="post", color=color,
                            linewidth=1.3, label=nombre.replace("-component", ""))
        arriba.set_ylabel("Pods listos", size=8, color=SUAVE)
        arriba.set_ylim(-0.2, 3.5)
        arriba.legend(fontsize=6.8, ncol=3, frameon=False, loc="lower left", bbox_to_anchor=(0, 1.0))
        minutos = {}
        for c in registro["consultas"]:
            m = int((c["t"] - corte) // 10)
            ok, mal = minutos.get(m, (0, 0))
            minutos[m] = (ok + c["ok"], mal + (not c["ok"]))
        xs = sorted(minutos)
        abajo.bar([x / 6 for x in xs], [minutos[x][0] / 10 for x in xs], width=1 / 6 * 0.9, color=VERDE, align="edge")
        abajo.bar([x / 6 for x in xs], [minutos[x][1] / 10 for x in xs], bottom=[minutos[x][0] / 10 for x in xs],
                  width=1 / 6 * 0.9, color=ROJO, align="edge")
        abajo.set_ylabel("Consultas por segundo", size=8, color=SUAVE)
        abajo.set_xlabel("Minutos desde el corte", size=8, color=SUAVE)
        fin_corte = ((ev.get("listo_otra_vez") or ev.get("reconexion") or ev.get("fin") or corte) - corte) / 60
        for ax in (arriba, abajo):
            ax.axvspan(0, fin_corte, color=ROJO, alpha=0.07, lw=0)
            if ev.get("no_listo"):
                ax.axvline((ev["no_listo"] - corte) / 60, color=GRIS, linestyle="--", linewidth=0.9)
            ax.axvline(0, color=TINTA, linewidth=0.9)

    notas(pdf, [
        "El nodo se desconecta a mano; el corte se cuenta desde que se presiona Enter.",
        "Por defecto Kubernetes espera 300 s antes de recrear en otro nodo los Pods de un nodo NotReady "
        "(Single Player y Multiplayer, 30 s).",
        "Los Pods de bases de datos quedan ligados al volumen de su nodo: no se mueven; el replica set de MongoDB "
        "sigue con 2 de 3 miembros y un primario de MySQL o PostgreSQL se promueve a mano.",
        "PC-A aloja el único plano de control y la entrada HTTPS: su pérdida queda fuera de este escenario.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


def opciones(cli):
    cli.add_argument("--nodo", help="Nodo agente a desconectar. Por defecto, el primero que no es plano de control.")
    cli.add_argument("--minutos", type=float, default=8, help="Minutos de medición después del corte (8).")


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe, opciones=opciones))
