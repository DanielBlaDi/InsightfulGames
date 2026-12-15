#!/usr/bin/env python3
"""Escenarios de seguridad del WAF (WAF1 inyección SQL y WAF2 XSS), con y sin el patrón, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_waf.py

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Con el patrón: envía cargas de inyección SQL y de XSS (en la consulta y en el cuerpo del inicio de sesión)
     a las dos entradas públicas, que pasan por waf-web y waf-mobile (ModSecurity con OWASP CRS).
  3. Envía peticiones legítimas (salud, inicio de sesión fallido normal, una FEN, un PGN) para contar falsos
     positivos, y revisa en el registro de auditoría de cada WAF las reglas CRS que saltaron.
  4. Sin el patrón: abre un port-forward a cada reverse proxy (detrás del WAF) y envía exactamente las mismas
     cargas, verificando su certificado con la CA interna (ConfigMap ca-interna, solo la parte pública).
  5. Escribe out/waf/<fecha>/informe-waf.pdf con gráficas y resultados.

No cambia nada en el clúster. Los ataques son inicios de sesión con usuarios raros: Auth responde 401.
Tarda 1 o 2 minutos. Para rehacer solo el PDF: --solo-informe out/waf/<fecha>
"""

from pathlib import Path
import re
import time
from urllib.parse import quote

from escenarios_comun import (
    GRIS, ROJO, SUAVE, Kube, Pdf, ahora, cargar, carpeta_privada, codigo_error,
    confirmar, contexto_activo, contexto_tls, correr_protegido, encabezado, estilo, fila_fecha, fila_imagenes,
    guardar, host_de, imagenes_de, leyenda, notas, nueva_carpeta, origen_del_cluster, pct, peticion, principal,
    reenvios, rfc3339, sin_datos, tabla_criterios, tabla_escenario, veredicto,
)

SQLI = ["' OR '1'='1", "admin'--", "' UNION SELECT username, password FROM users--", "1; DROP TABLE users--",
        "' AND SLEEP(5)--", "1' OR 1=1#"]
XSS = ["<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "<svg/onload=alert(document.cookie)>",
       "javascript:alert(1)", "\"><iframe src=javascript:alert(1)>"]
FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
PGN = '[Event "Partida amistosa"]\n[White "Ana"]\n[Black "Luis"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0'
ENTRADAS = {"web": {"puerto": 30443, "prefijo": "/api", "salud": "/api/health", "proxy": "reverse-proxy-web"},
            "movil": {"puerto": 30444, "prefijo": "", "salud": "/health", "proxy": "reverse-proxy-mobile"}}


def casos():
    """(tipo, descripción, entrada, método, ruta, cuerpo). tipo: sqli, xss o legitima."""
    lista = []
    for entrada, e in ENTRADAS.items():
        login = f"{e['prefijo']}/auth/login"
        for tipo, cargas in (("sqli", SQLI), ("xss", XSS)):
            for carga in cargas:
                lista.append((tipo, f"consulta: {carga}", entrada, "GET", f"{e['salud']}?q={quote(carga)}", None))
                lista.append((tipo, f"cuerpo del login: {carga}", entrada, "POST", login,
                              {"username": carga, "password": "Clave-1234"}))
        lista += [
            ("legitima", "salud", entrada, "GET", e["salud"], None),
            ("legitima", "consulta normal", entrada, "GET", f"{e['salud']}?q=hola%20mundo&pagina=2", None),
            ("legitima", "una FEN en la consulta", entrada, "GET", f"{e['salud']}?fen={quote(FEN)}", None),
            ("legitima", "inicio de sesión fallido normal", entrada, "POST", login,
             {"username": "jugador_1", "password": "Clave-1234"}),
            ("legitima", "importación PGN (sin sesión)", entrada, "POST", f"{e['prefijo']}/games/import", {"pgn": PGN}),
            ("legitima", "historial (sin sesión)", entrada, "GET", f"{e['prefijo']}/games?limit=5", None),
        ]
    return lista


def enviar(host, puerto, lista, ctx=None, nombre_tls=None, quitar_prefijo=False):
    resultados = []
    for tipo, descripcion, entrada, metodo, ruta, cuerpo in lista:
        r = peticion(host, puerto(entrada), metodo, ruta, cuerpo, ctx=ctx, nombre_tls=nombre_tls(entrada)
                     if nombre_tls else None, timeout=10)
        resultados.append({"tipo": tipo, "descripcion": descripcion, "entrada": entrada, "metodo": metodo,
                           "ruta": ruta, "estado": r["estado"], "codigo": codigo_error(r), "error": r["error"]})
        time.sleep(0.15)   # por debajo del límite de 10/s de Nginx en el inicio de sesión
    return resultados


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    host = host_de(origen)
    imagenes = imagenes_de(k, ["waf-web", "waf-mobile"])
    config = {n: k.json("get", "configmap", f"{n}-config").get("data", {}) for n in ("waf-web", "waf-mobile")}
    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    confirmar(args, "El ensayo envía cargas de inyección SQL y XSS a las dos entradas y, por port-forward, a los "
                    "reverse proxies. No cambia nada en el clúster.")
    carpeta = nueva_carpeta("waf")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "imagenes": imagenes,
            "modsecurity": {n: {c: d.get(c) for c in ("MODSEC_RULE_ENGINE", "MODSEC_AUDIT_ENGINE")}
                            for n, d in config.items()}}
    guardar(carpeta, meta)

    def cuerpo():
        desde = ahora()
        print("Con el patrón: a través de los WAF...")
        con = enviar(host, lambda e: ENTRADAS[e]["puerto"], casos())
        guardar(carpeta, con, "con-waf.json")
        time.sleep(2)
        reglas = {}
        for waf in ("waf-web", "waf-mobile"):
            registro = k("logs", f"deployment/{waf}", f"--since-time={rfc3339(desde)}", "--tail=-1", check=False,
                         timeout=60)
            reglas[waf] = sorted(set(re.findall(r"\b9(?:41|42)\d{3}\b", registro)))
        guardar(carpeta, reglas, "reglas.json")

        print("Sin el patrón: directo a los reverse proxies por port-forward...")
        ca = k.json("get", "configmap", "ca-interna").get("data", {}).get("ca.crt")
        if not ca:
            raise RuntimeError("El ConfigMap ca-interna no tiene ca.crt")
        with carpeta_privada("ig-waf-") as privado:
            (privado / "ca.crt").write_text(ca, encoding="utf-8")
            ctx = contexto_tls(ca=str(privado / "ca.crt"))
            destinos = [(f"deployment/{ENTRADAS[e]['proxy']}", 8443) for e in ENTRADAS]
            with reenvios(contexto, destinos) as puertos:
                locales = dict(zip(ENTRADAS, puertos))
                atacantes = [c for c in casos() if c[0] != "legitima"]
                sin = enviar("127.0.0.1", lambda e: locales[e], atacantes, ctx=ctx,
                             nombre_tls=lambda e: ENTRADAS[e]["proxy"])
        guardar(carpeta, sin, "sin-waf.json")

    codigo = correr_protegido(carpeta, meta, cuerpo)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def contar(resultados, tipo, entrada=None):
    filas = [r for r in resultados or [] if r["tipo"] == tipo and (entrada is None or r["entrada"] == entrada)]
    return sum(r["estado"] == 403 for r in filas), len(filas)


def criterios(con, sin, reglas):
    lista = []
    for tipo, nombre in (("sqli", "WAF1: inyección SQL"), ("xss", "WAF2: XSS")):
        b, n = contar(con, tipo)
        detalle = " · ".join(f"{e}: {pct(*contar(con, tipo, e))}" for e in ENTRADAS)
        lista.append((f"{nombre} bloqueada con 403 en el 100 % de los intentos, en ambas entradas",
                      veredicto(n and b == n, bool(n)), detalle))
    leg = [r for r in con or [] if r["tipo"] == "legitima"]
    falsos = [r for r in leg if r["estado"] in (0, 403)]
    lista.append(("Peticiones legítimas respondidas (0 falsos positivos)", veredicto(leg and not falsos, bool(leg)),
                  f"{len(leg) - len(falsos)} de {len(leg)} sin 403"
                  + (": " + ", ".join(f"{r['entrada']} {r['descripcion']}" for r in falsos[:3]) if falsos else "")))
    todas = sorted({r for lista_ in (reglas or {}).values() for r in lista_})
    lista.append(("El registro de auditoría del WAF anota las reglas CRS de SQL (942xxx) y XSS (941xxx)",
                  veredicto(any(r.startswith("942") for r in todas) and any(r.startswith("941") for r in todas),
                            reglas is not None),
                  ", ".join(todas[:10]) + ("…" if len(todas) > 10 else "") if todas else "ninguna regla encontrada"))
    if sin:
        pasan = [r for r in sin if r["estado"] not in (0, 403)]
        lista.append(("Sin el patrón (directo al reverse proxy), las mismas cargas llegan a la aplicación",
                      veredicto(len(pasan) == len(sin), bool(sin)),
                      f"{len(pasan)} de {len(sin)} no bloqueadas (respondió el gateway o Auth)"))
    else:
        lista.append(("Sin el patrón (directo al reverse proxy), las mismas cargas llegan a la aplicación",
                      "Sin datos", "—"))
    return lista


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    con, sin, reglas = cargar(carpeta / "con-waf.json"), cargar(carpeta / "sin-waf.json"), cargar(carpeta / "reglas.json")
    ruta = carpeta / "informe-waf.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · WAF en K3s · {fecha} UTC")
    mod = meta.get("modsecurity", {}).get("waf-web", {})
    encabezado(pdf, "Escenarios de seguridad: Web Application Firewall (WAF1 y WAF2)",
               "InsightfulGames · Prototipo 4 · ModSecurity con OWASP CRS en waf-web y waf-mobile", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entradas", f"{meta.get('origen', '')} (waf-web) y puerto 30444 (waf-mobile)"],
                   fila_imagenes(meta),
                   ["ModSecurity", f"SecRuleEngine {mod.get('MODSEC_RULE_ENGINE', '—')} · auditoría "
                                   f"{mod.get('MODSEC_AUDIT_ENGINE', '—')}"],
               ], meta)
    tabla_escenario(pdf, [
        ("Fuente", "Un cliente externo con acceso a cualquiera de las dos entradas HTTPS."),
        ("Estímulo", f"WAF1: {len(SQLI)} cargas de inyección SQL; WAF2: {len(XSS)} cargas de XSS; cada una en la "
                     "consulta y en el cuerpo de POST /auth/login."),
        ("Artefacto", "waf-web y waf-mobile y sus reglas de inspección. Sin el patrón: las mismas cargas directo al "
                      "reverse proxy, que está detrás del WAF."),
        ("Entorno", "Operación normal en el clúster K3s."),
        ("Respuesta", "El WAF bloquea con 403 sin reenviar al reverse proxy y lo anota en su registro de auditoría."),
        ("Medida", "100 % de las cargas bloqueadas; las peticiones legítimas siguen respondiendo (0 falsos "
                   "positivos)."),
    ])
    tabla_criterios(pdf, criterios(con, sin, reglas))

    pdf.bloque("Cargas bloqueadas, con y sin el WAF", 3.0,
               "Por tipo y entrada: cuántas recibieron 403 del WAF (rojo) y cuántas llegaron a la aplicación (gris). "
               "Sin el WAF se envían las mismas cargas directo al reverse proxy.")
    ax = pdf.ejes(3.0, izquierda=2.2, arriba=0.4)[0]
    estilo(ax, rejilla="x")
    grupos = [(f"{t.upper()} · {e} · {etq}", datos, t, e) for t in ("sqli", "xss") for e in ENTRADAS
              for etq, datos in (("con WAF", con), ("sin WAF", sin))]
    if not con:
        sin_datos(ax)
    else:
        for fila, (texto, datos, tipo, entrada) in enumerate(grupos):
            b, n = contar(datos, tipo, entrada)
            ax.barh(fila, b, color=ROJO, height=0.62)
            ax.barh(fila, n - b, left=b, color=GRIS, height=0.62)
        ax.set_yticks(range(len(grupos)), [g[0] for g in grupos], size=7.5)
        ax.invert_yaxis()
        ax.set_xlabel("Peticiones", size=8, color=SUAVE)
        leyenda(ax, [("403 del WAF", ROJO), ("llegó a la aplicación", GRIS)])

    filas = [["Tipo", "Entrada", "Petición", "Con WAF", "Sin WAF"]]
    sin_por = {(r["entrada"], r["metodo"], r["ruta"], r["descripcion"]): r for r in sin or []}
    fondos = {}
    for i, r in enumerate(con or [], 1):
        otro = sin_por.get((r["entrada"], r["metodo"], r["ruta"], r["descripcion"]))
        filas.append([{"sqli": "SQL", "xss": "XSS", "legitima": "legítima"}[r["tipo"]], r["entrada"],
                      f"{r['metodo']} {r['descripcion']}", str(r["estado"]) if r["estado"] else "sin respuesta",
                      str(otro["estado"]) if otro else "—"])
        bien = r["estado"] == 403 if r["tipo"] != "legitima" else r["estado"] not in (0, 403)
        fondos[(i, 3)] = "#DCEFD9" if bien else "#F6D5D2"
    anchos = [0.08, 0.08, 0.62, 0.11, 0.11]
    pdf.bloque("Todas las peticiones", pdf.alto_tabla(filas, anchos, size=7),
               "Las peticiones legítimas solo se envían con el WAF; por eso no tienen valor sin él.")
    pdf.tabla(filas, anchos, size=7, fondos=fondos)

    notas(pdf, [
        "Un 403 lo produce el WAF (ModSecurity); el reverse proxy responde 404 a lo interno y Auth 401 a un inicio de "
        "sesión fallido, así que los códigos no se confunden.",
        "El port-forward al reverse proxy salta el WAF a propósito, solo para el brazo sin el patrón; desde fuera del "
        "clúster el proxy no es alcanzable (lo comprueba el escenario de segmentación).",
        "Las cargas legítimas incluyen una FEN y un PGN, contenidos propios del juego que no deben confundirse con "
        "ataques.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe))
