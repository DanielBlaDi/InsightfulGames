#!/usr/bin/env python3
"""Escenarios de seguridad del Reverse Proxy (S1, S2 y S3) en las dos entradas, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_reverse_proxy.py [--ssh-legitimo usuario@otro-equipo]

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Pide dos cuentas de prueba distintas: la 1 es el usuario legítimo y el atacante de S3; la 2 es la víctima.
  3. S1, fuerza bruta: 300 intentos de inicio de sesión con clave falsa por 50 conexiones (50 por segundo)
     contra cada entrada. Cuenta cuántos frena Nginx (429) y cuántos llegan a Auth (401) por segundo.
     El usuario legítimo inicia sesión durante el ataque desde otro equipo si se da --ssh-legitimo
     (curl por SSH; la clave viaja por la entrada estándar), y siempre desde este equipo al terminar.
  4. S2, acceso a lo interno: variantes de /api/internal y /internal (mayúsculas, %69, //, .., ;) con varios
     métodos, revisa en los registros de los gateways que ninguna llegó, y prueba por TCP los puertos de los
     componentes en la IP de Tailscale de cada nodo.
  5. S3, suplantación: la cuenta 1 pide sus datos con X-User-Id = id de la cuenta 2, con y sin token.
  6. Escribe out/reverse-proxy/<fecha>/informe-reverse-proxy.pdf con gráficas y resultados.

No cambia nada en el clúster. Tarda 1 o 2 minutos.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/reverse-proxy/<fecha>
"""

import http.client
import json
from pathlib import Path
import re
import subprocess
import threading
import time

from escenarios_comun import (
    AMBAR, AZUL, PUERTO_HTTP, PUERTO_MOVIL, ROJO, SUAVE, TINTA, VERDE, Kube, Pdf, ahora, cargar, codigo_error,
    confirmar, contexto_activo, contexto_tls, correr_protegido, encabezado, estilo, fila_fecha, guardar, host_de,
    json_de, leyenda, nodos, notas, nueva_carpeta, origen_del_cluster, pct, pedir_cuenta, peticion,
    principal, puertos_abiertos, puertos_de_servicios, rfc3339, sin_datos, tabla_criterios, tabla_escenario,
    veredicto,
)

ENTRADAS = (("web", 30443, "/api/auth/login", "/api"), ("movil", PUERTO_MOVIL, "/auth/login", ""))
INTENTOS, CONEXIONES, TASA = 300, 50, 50
LIMITE_NGINX = 10
RUTAS_INTERNAS = {
    "web": ["/api/internal/auth/login", "/API/Internal/logic/games", "/api//internal/x", "/api/%69nternal/x",
            "/api/./internal/x", "/api/x/../internal/x", "/api/internal;x", "/api/INTERNAL/auth/quota/create-game"],
    "movil": ["/internal/auth/login", "/INTERNAL/x", "//internal/x", "/%69nternal/x", "/./internal/x",
              "/x/../internal/x", "/internal;x"],
}
METODOS = ("GET", "POST", "DELETE")
PATRON_INTERNO = re.compile(r'"[A-Z]+ [^"]*(?:internal|%69nternal)[^"]* HTTP/', re.I)


# ---------------------------------------------------------------- S1

def ataque(host, puerto, ruta):
    """300 intentos con clave falsa, 50 conexiones persistentes, a 50 por segundo en total."""
    usuario = f"atacante{int(time.time()) % 100000}"
    muestras, lock = [], threading.Lock()
    turno = {"n": 0}
    inicio = time.monotonic()

    def trabajador():
        conexion = None
        while True:
            with lock:
                if turno["n"] >= INTENTOS:
                    break
                n = turno["n"]
                turno["n"] += 1
            espera = inicio + n / TASA - time.monotonic()
            if espera > 0:
                time.sleep(espera)
            t = time.monotonic() - inicio
            try:
                if conexion is None:
                    conexion = http.client.HTTPSConnection(host, puerto, timeout=10, context=contexto_tls())
                conexion.request("POST", ruta, body=json.dumps({"username": usuario, "password": "clave-falsa-123"}),
                                 headers={"Content-Type": "application/json"})
                r = conexion.getresponse()
                r.read()
                estado = r.status
                if r.getheader("connection", "").lower() == "close":
                    conexion.close()
                    conexion = None
            except (OSError, http.client.HTTPException):
                estado = 0
                if conexion:
                    conexion.close()
                conexion = None
            muestras.append({"t": round(t, 3), "estado": estado, "s": round(time.monotonic() - inicio - t, 4)})
        if conexion:
            conexion.close()

    hilos = [threading.Thread(target=trabajador) for _ in range(CONEXIONES)]
    for h in hilos:
        h.start()
    for h in hilos:
        h.join()
    return sorted(muestras, key=lambda m: m["t"])


def login_remoto(destino, host, cuenta):
    cuerpo = json.dumps({"username": cuenta["usuario"], "password": cuenta["clave"]})
    orden = (f"curl -s -o /dev/null -w '%{{http_code}}' -m 8 -H 'Content-Type: application/json' "
             f"--data-binary @- https://{host}:30443/api/auth/login")
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", destino, orden], input=cuerpo,
                           capture_output=True, text=True, timeout=25)
        return int(r.stdout.strip()[-3:] or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def s1(host, cuenta, ssh):
    resultado = {}
    for entrada, puerto, ruta, _ in ENTRADAS:
        print(f"  S1 · {entrada}: {INTENTOS} intentos con clave falsa...")
        legitimos, alto = [], threading.Event()

        def remoto():
            while not alto.is_set():
                t = time.time()
                legitimos.append({"desde": "otro equipo", "estado": login_remoto(ssh, host, cuenta)})
                alto.wait(max(0, 1 - (time.time() - t)))

        hilo = threading.Thread(target=remoto) if ssh and entrada == "web" else None
        if hilo:
            hilo.start()
        muestras = ataque(host, puerto, ruta)
        alto.set()
        if hilo:
            hilo.join()
        time.sleep(2)
        for _ in range(3):
            r = peticion(host, puerto, "POST", ruta, {"username": cuenta["usuario"], "password": cuenta["clave"]})
            legitimos.append({"desde": "este equipo, tras el ataque", "estado": r["estado"]})
            time.sleep(0.5)
        resultado[entrada] = {"muestras": muestras, "legitimos": legitimos}
        time.sleep(3)
    return resultado


# ---------------------------------------------------------------- S2

def s2(k, host, desde):
    rutas = []
    for entrada, puerto, _, _ in ENTRADAS:
        for ruta in RUTAS_INTERNAS[entrada]:
            for metodo in METODOS:
                r = peticion(host, puerto, metodo, ruta, {} if metodo == "POST" else None, timeout=8)
                rutas.append({"entrada": entrada, "metodo": metodo, "ruta": ruta, "estado": r["estado"],
                              "codigo": codigo_error(r)})
                time.sleep(0.05)
    time.sleep(2)
    llegadas = []
    for gateway in ("api-gateway-component", "api-gateway-mobile"):
        salida = k("logs", "-l", f"app.kubernetes.io/name={gateway}", "--prefix", "--tail=-1",
                   f"--since-time={rfc3339(desde)}", "--max-log-requests=10", check=False, timeout=90)
        llegadas += [l for l in salida.splitlines() if PATRON_INTERNO.search(l)]
    lista = nodos(k)
    puertos = puertos_de_servicios(k)
    objetivos = [(n["ip"], p) for n in lista if n["ip"] for p in [*puertos, PUERTO_HTTP, 30443, PUERTO_MOVIL]]
    abiertos = puertos_abiertos(objetivos)
    escaneo = [{"nodo": n["nombre"], "ip": n["ip"], "puerto": p, "servicio": puertos.get(p, "NodePort del WAF"),
                "abierto": abiertos[(n["ip"], p)], "publicado": p in (PUERTO_HTTP, 30443, PUERTO_MOVIL)}
               for n in lista if n["ip"] for p in [*puertos, PUERTO_HTTP, 30443, PUERTO_MOVIL]]
    return {"rutas": rutas, "llegadas": llegadas, "escaneo": escaneo}


# ---------------------------------------------------------------- S3

def s3(host, atacante, victima):
    pruebas = []
    cabeceras = {"web": {"Cookie": f"session={atacante['token']}"},
                 "movil": {"Authorization": f"Bearer {atacante['token']}"}}
    rutas = {"web": ["/api/profile/me", "/api/stats/me", "/api/games?limit=5"],
             "movil": ["/profile/me", "/stats/me", "/games?limit=5"]}
    for entrada, puerto, _, _ in ENTRADAS:
        for ruta in rutas[entrada]:
            for nombre_cabecera in ("X-User-Id", "x-user-id", "X_User_Id"):
                r = peticion(host, puerto, "GET", ruta, cabeceras={**cabeceras[entrada], nombre_cabecera: victima["id"]})
                texto = r["cuerpo"].decode("utf-8", "replace")
                datos = json_de(r)
                propio = isinstance(datos, dict) and datos.get("userId") in (None, atacante["id"])
                pruebas.append({"entrada": entrada, "ruta": ruta, "cabecera": nombre_cabecera, "token": True,
                                "estado": r["estado"], "datos_victima": victima["id"] in texto,
                                "ok": r["estado"] == 200 and victima["id"] not in texto and propio})
            r = peticion(host, puerto, "GET", ruta, cabeceras={"X-User-Id": victima["id"]})
            texto = r["cuerpo"].decode("utf-8", "replace")
            pruebas.append({"entrada": entrada, "ruta": ruta, "cabecera": "X-User-Id", "token": False,
                            "estado": r["estado"], "datos_victima": victima["id"] in texto,
                            "ok": r["estado"] == 401 and victima["id"] not in texto})
    return pruebas


# ---------------------------------------------------------------- ensayo

def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    host = host_de(origen)
    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    confirmar(args, "El ensayo envía 300 intentos de inicio de sesión fallidos por entrada, rutas internas y "
                    "un escaneo de puertos a los nodos. No cambia nada en el clúster.")
    carpeta = nueva_carpeta("reverse-proxy")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "ssh_legitimo": bool(args.ssh_legitimo)}
    guardar(carpeta, meta)

    def cuerpo():
        cuenta = pedir_cuenta(host, "Cuenta 1 (usuario legítimo y atacante de S3)")
        victima = pedir_cuenta(host, "Cuenta 2 (víctima de S3; debe ser distinta)")
        if cuenta["id"] == victima["id"]:
            raise RuntimeError("Las dos cuentas deben ser distintas")
        desde = ahora()
        print("\nS1: fuerza bruta contra el inicio de sesión")
        guardar(carpeta, s1(host, cuenta, args.ssh_legitimo), "s1.json")
        print("S2: rutas internas y puertos")
        guardar(carpeta, s2(k, host, desde), "s2.json")
        print("S3: suplantación con X-User-Id")
        guardar(carpeta, s3(host, cuenta, victima), "s3.json")

    codigo = correr_protegido(carpeta, meta, cuerpo)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def resumen_s1(datos):
    res = {}
    for entrada, d in (datos or {}).items():
        muestras = d["muestras"]
        por_segundo = {}
        for m in muestras:
            s = int(m["t"])
            fila = por_segundo.setdefault(s, {"auth": 0, "frenados": 0, "otros": 0})
            clave = "frenados" if m["estado"] == 429 else "auth" if m["estado"] in (200, 401) else "otros"
            fila[clave] += 1
        segundos = sorted(por_segundo)
        sostenido = [por_segundo[s]["auth"] for s in segundos[2:-1]] or [por_segundo[s]["auth"] for s in segundos]
        legitimos = d["legitimos"]
        res[entrada] = {"por_segundo": por_segundo, "n": len(muestras),
                        "auth": sum(f["auth"] for f in por_segundo.values()),
                        "frenados": sum(f["frenados"] for f in por_segundo.values()),
                        "otros": sum(f["otros"] for f in por_segundo.values()),
                        "sostenido": max(sostenido) if sostenido else None,
                        "remotos": [l for l in legitimos if l["desde"] == "otro equipo"],
                        "locales": [l for l in legitimos if l["desde"] != "otro equipo"]}
    return res


def criterios(meta, r1, d2, d3):
    lista = []
    for entrada, nombre in (("web", "web"), ("movil", "móvil")):
        r = r1.get(entrada)
        lista.append((f"S1 {nombre}: tras la ráfaga, a Auth llegan como mucho 10 intentos por segundo",
                      veredicto(r and r["sostenido"] is not None and r["sostenido"] <= LIMITE_NGINX + 1, bool(r)),
                      f"máximo sostenido {r['sostenido']}/s · {r['frenados']} de {r['n']} frenados con 429" if r else "—"))
    web = r1.get("web")
    remotos = web["remotos"] if web else []
    lista.append(("S1: el usuario legítimo inicia sesión desde otro equipo durante el ataque",
                  veredicto(remotos and all(l["estado"] == 200 for l in remotos), bool(remotos))
                  if meta.get("ssh_legitimo") else "No evaluado",
                  pct(sum(l["estado"] == 200 for l in remotos), len(remotos)) if remotos
                  else "use --ssh-legitimo usuario@otro-equipo para medirlo"))
    locales = [l for r in r1.values() for l in r["locales"]]
    lista.append(("S1: al terminar el ataque, el usuario legítimo inicia sesión (el límite no bloquea la cuenta)",
                  veredicto(locales and all(l["estado"] == 200 for l in locales), bool(locales)),
                  pct(sum(l["estado"] == 200 for l in locales), len(locales))))
    rutas = (d2 or {}).get("rutas", [])
    bloqueadas = [r for r in rutas if r["estado"] in (400, 403, 404)]
    lista.append(("S2: el 100 % de las rutas internas se bloquea en el borde (404, 400 o 403)",
                  veredicto(rutas and len(bloqueadas) == len(rutas), bool(rutas)), pct(len(bloqueadas), len(rutas))))
    lista.append(("S2: ninguna petición interna llegó a un gateway (registros)",
                  veredicto(d2 and not d2["llegadas"], d2 is not None),
                  f"{len(d2['llegadas'])} líneas" if d2 else "—"))
    internos = [e for e in (d2 or {}).get("escaneo", []) if not e["publicado"]]
    abiertos = [e for e in internos if e["abierto"]]
    lista.append(("S2: ningún puerto de componente responde en las IP de Tailscale de los nodos",
                  veredicto(internos and not abiertos, bool(internos)),
                  f"{len(abiertos)} abiertos de {len(internos)} probados"
                  + (": " + ", ".join(f"{e['nodo']}:{e['puerto']}" for e in abiertos[:6]) if abiertos else "")))
    con_datos = [p for p in (d3 or []) if p["datos_victima"]]
    lista.append(("S3: 0 % de respuestas con datos de la víctima al enviar X-User-Id",
                  veredicto(d3 and not con_datos and all(p["ok"] for p in d3), bool(d3)),
                  f"{len(con_datos)} de {len(d3)} con datos de la víctima · "
                  f"{sum(p['ok'] for p in d3)} de {len(d3)} con la respuesta esperada" if d3 else "—"))
    return lista


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    d1, d2, d3 = cargar(carpeta / "s1.json"), cargar(carpeta / "s2.json"), cargar(carpeta / "s3.json")
    r1 = resumen_s1(d1)
    ruta = carpeta / "informe-reverse-proxy.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Reverse Proxy en K3s · {fecha} UTC")
    encabezado(pdf, "Escenarios de seguridad: Reverse Proxy (S1, S2 y S3)",
               "InsightfulGames · Prototipo 4 · ataques a las dos entradas públicas del clúster", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entradas", f"{meta.get('origen', '')} (web: WAF → reverse-proxy-web) y puerto 30444 "
                                "(móvil: WAF → reverse-proxy-mobile)"],
               ], meta)
    tabla_escenario(pdf, [
        ("Fuente", "S1: atacante externo desde una IP del tailnet. S2: atacante en el tailnet. S3: usuario "
                   "autenticado malicioso."),
        ("Estímulo", "S1: 300 inicios de sesión con clave falsa. S2: variantes de /api/internal y conexiones a los "
                     "puertos de los nodos. S3: X-User-Id con el id de la víctima, con y sin token."),
        ("Artefacto", "reverse-proxy-web y reverse-proxy-mobile (Nginx) detrás de su WAF; configuración de red de "
                      "K3s; ambos gateways (S3)."),
        ("Entorno", "Operación normal del sistema completo en el clúster K3s, con usuarios legítimos activos."),
        ("Respuesta", "S1: Nginx deja pasar 10 intentos/s (ráfaga 20) y responde 429 al resto. S2: 404 o 400 sin "
                      "reenviar; ningún puerto interno responde. S3: Nginx borra la cabecera y el gateway toma la "
                      "identidad solo del JWT."),
        ("Medida", "S1: ≤ 10 intentos/s a Auth y 100 % de inicios legítimos. S2: 100 % bloqueado, 0 peticiones en "
                   "los gateways, 0 puertos abiertos. S3: 0 % de respuestas con datos de la víctima."),
    ])
    tabla_criterios(pdf, criterios(meta, r1, d2, d3))

    pdf.bloque("S1 · Intentos de inicio de sesión por segundo", 4.4,
               "Azul: llegaron a Auth (401, clave incorrecta). Ámbar: frenados por Nginx (429). La línea marca "
               "10 por segundo, el límite de los reverse proxies (ráfaga inicial de 20).")
    ejes = pdf.ejes(4.4, filas=2, separacion=0.55, arriba=0.4)
    for ax, (entrada, nombre) in zip(ejes, (("web", "Entrada web"), ("movil", "Entrada móvil"))):
        estilo(ax)
        ax.set_title(nombre, size=9, loc="right", color=TINTA, weight="bold")
        r = r1.get(entrada)
        if not r:
            sin_datos(ax)
            continue
        xs = sorted(r["por_segundo"])
        auth = [r["por_segundo"][x]["auth"] for x in xs]
        fren = [r["por_segundo"][x]["frenados"] for x in xs]
        ax.bar(xs, auth, color=AZUL, width=0.8)
        ax.bar(xs, fren, bottom=auth, color=AMBAR, width=0.8)
        ax.axhline(LIMITE_NGINX, color=TINTA, linestyle="--", linewidth=0.8)
        ax.set_ylabel("Intentos", size=8, color=SUAVE)
        ax.set_xlabel("Segundo del ataque", size=8, color=SUAVE)
    leyenda(ejes[0], [("llegaron a Auth (401)", AZUL), ("frenados por Nginx (429)", AMBAR)])

    if d2:
        filas = [["Entrada", "Ruta", "GET", "POST", "DELETE"]]
        por_ruta = {}
        for r in d2["rutas"]:
            por_ruta.setdefault((r["entrada"], r["ruta"]), {})[r["metodo"]] = r["estado"]
        fondos = {}
        for i, ((entrada, ruta_), estados) in enumerate(por_ruta.items(), 1):
            filas.append([entrada, ruta_, *(str(estados.get(m, "—")) for m in METODOS)])
            for j, m in enumerate(METODOS, 2):
                fondos[(i, j)] = "#DCEFD9" if estados.get(m) in (400, 403, 404) else "#F6D5D2"
        anchos = [0.12, 0.52, 0.12, 0.12, 0.12]
        pdf.bloque("S2 · Rutas internas desde fuera", pdf.alto_tabla(filas, anchos),
                   "Código HTTP recibido. Verde: bloqueada en el borde (404 del proxy, 400 por ruta inválida o 403 del "
                   "WAF). Rojo: cualquier otra respuesta.")
        pdf.tabla(filas, anchos, fondos=fondos)

        nodos_ = sorted({e["nodo"] for e in d2["escaneo"]})
        puertos = sorted({e["puerto"] for e in d2["escaneo"]})
        alto = 0.32 * len(nodos_) + 1.3
        pdf.bloque("S2 · Puertos en las IP de Tailscale de los nodos", alto,
                   "Conexión TCP desde este equipo. Gris: cerrado; rojo: puerto de un componente abierto (fallo); "
                   "verde: NodePort publicado del WAF (esperado solo donde corre el WAF).")
        ax = pdf.ejes(alto, izquierda=0.7, abajo=0.65, arriba=0.15)[0]
        estilo(ax, rejilla=None)
        from matplotlib.patches import Rectangle
        indice = {(e["nodo"], e["puerto"]): e for e in d2["escaneo"]}
        for fila, nodo in enumerate(nodos_):
            for col, puerto in enumerate(puertos):
                e = indice.get((nodo, puerto))
                if not e:
                    continue
                color = (VERDE if e["publicado"] else ROJO) if e["abierto"] else "#E4E0D6"
                ax.add_patch(Rectangle((col, fila), 0.92, 0.85, color=color))
        ax.set_xlim(0, len(puertos))
        ax.set_ylim(len(nodos_), 0)
        ax.set_xticks([c + 0.46 for c in range(len(puertos))], [str(p) for p in puertos], size=6.5, rotation=90)
        ax.set_yticks([f + 0.42 for f in range(len(nodos_))], nodos_, size=7.5)

    if d3:
        filas = [["Entrada", "Ruta", "Cabecera", "Token", "HTTP", "Datos de la víctima"]]
        for p in d3:
            filas.append([p["entrada"], p["ruta"], p["cabecera"], "atacante" if p["token"] else "ninguno",
                          str(p["estado"]), "sí" if p["datos_victima"] else "no"])
        anchos = [0.1, 0.3, 0.16, 0.14, 0.1, 0.2]
        pdf.bloque("S3 · Suplantación con X-User-Id", pdf.alto_tabla(filas, anchos, size=7.4),
                   "Con token debe responder 200 con los datos del atacante; sin token, 401. Nunca datos de la víctima.")
        pdf.tabla(filas, anchos, size=7.4, fondos={(i + 1, 5): "#DCEFD9" if p["ok"] else "#F6D5D2"
                                                   for i, p in enumerate(d3)})

    notas(pdf, [
        "El límite de Nginx cuenta por IP real del cliente: el WAF la envía en X-Real-IP y cada proxy la restaura "
        "(set_real_ip_from 10.42.0.0/16). Por eso un usuario de otro equipo no queda frenado por el ataque.",
        "Los intentos de S1 usan un usuario inexistente: Auth responde 401 a los que pasan el límite.",
        "Los puertos de la infraestructura de K3s (6443, 10250) no son de componentes y no se prueban.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


def opciones(cli):
    cli.add_argument("--ssh-legitimo", metavar="DESTINO",
                     help="Otro equipo del tailnet (usuario@host) desde el que el usuario legítimo inicia sesión "
                          "durante el ataque, con curl por SSH.")


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe, opciones=opciones))
