#!/usr/bin/env python3
"""Escenarios de seguridad del canal seguro (SC1, SC2 y SC3) en las dos entradas, e informe en PDF.

Ejecútelo en Linux o WSL, desde la raíz del repositorio y con kubectl apuntando al clúster:

    python3 k8s/pruebas/escenario_canal_seguro.py

Qué hace, en orden:
  1. La primera vez instala matplotlib en ~/.cache/insightfulgames-pruebas.
  2. Pide una cuenta de prueba (para revisar los atributos de la cookie de sesión).
  3. SC1: negocia TLS 1.0, 1.1, 1.2 y 1.3 con cada entrada y anota la versión y el cifrado aceptados.
  4. SC2: valida el certificado público (emisor, nombre y vigencia); comprueba que se rechaza al usar la IP en
     vez del nombre y al confiar en otra CA; revisa que cada WAF verifique a su reverse proxy con la CA interna
     y SNI (configuración y una conexión desde el propio WAF, con y sin la CA).
  5. SC3: HTTP en claro al 30080 y a los puertos TLS, con una marca única que se busca después en los
     registros de los proxies y del gateway (no debe aparecer); HSTS; cookie Secure, HttpOnly y SameSite.
  6. Escribe out/canal-seguro/<fecha>/informe-canal-seguro.pdf con los resultados.

No cambia nada en el clúster. Tarda menos de un minuto.
Para rehacer solo el PDF de una corrida anterior: --solo-informe out/canal-seguro/<fecha>
"""

from datetime import datetime, timezone
from pathlib import Path
import socket
import ssl
import time
import uuid

from escenarios_comun import (
    PUERTO_HTTP, PUERTO_MOVIL, Kube, Pdf, ahora, cargar, carpeta_privada, confirmar, contexto_activo,
    contexto_tls, correr_protegido, encabezado, fila_fecha, guardar, host_de, nodos, notas, nueva_carpeta,
    origen_del_cluster, pedir_cuenta, peticion, principal, rfc3339, tabla_criterios, tabla_escenario, veredicto,
)

ENTRADAS = (("web", 30443), ("movil", PUERTO_MOVIL))
VERSIONES = (("TLS 1.0", ssl.TLSVersion.TLSv1, False), ("TLS 1.1", ssl.TLSVersion.TLSv1_1, False),
             ("TLS 1.2", ssl.TLSVersion.TLSv1_2, True), ("TLS 1.3", ssl.TLSVersion.TLSv1_3, True))
WAFS = (("waf-web", "reverse-proxy-web"), ("waf-mobile", "reverse-proxy-mobile"))


def negociar(host, puerto, version):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_default_certs()
    try:
        ctx.minimum_version = ctx.maximum_version = version
        if version < ssl.TLSVersion.TLSv1_2:
            ctx.set_ciphers("DEFAULT:@SECLEVEL=0")
    except (ValueError, ssl.SSLError) as error:
        return {"resultado": "no evaluable", "detalle": f"este cliente no ofrece esa versión ({error})"}
    try:
        with socket.create_connection((host, puerto), timeout=8) as s, ctx.wrap_socket(s, server_hostname=host) as t:
            return {"resultado": "aceptada", "detalle": f"{t.version()} · {t.cipher()[0]}"}
    except ssl.SSLError as error:
        texto = str(error)
        if "NO_PROTOCOLS_AVAILABLE" in texto or "no protocols available" in texto:
            return {"resultado": "no evaluable", "detalle": "este cliente no puede ofrecer esa versión"}
        return {"resultado": "rechazada", "detalle": texto[:140]}
    except OSError as error:
        return {"resultado": "error de red", "detalle": str(error)[:140]}


def certificado(host, puerto):
    ctx = contexto_tls()
    with socket.create_connection((host, puerto), timeout=8) as s, ctx.wrap_socket(s, server_hostname=host) as t:
        c = t.getpeercert()
    emisor = dict(x[0] for x in c.get("issuer", []))
    vence = datetime.strptime(c["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    return {"emisor": f"{emisor.get('organizationName', '')} {emisor.get('commonName', '')}".strip(),
            "nombres": [v for k, v in c.get("subjectAltName", []) if k == "DNS"],
            "vence": vence.isoformat(), "dias": (vence - datetime.now(timezone.utc)).days}


def conexion_falla(host, puerto, ctx, nombre):
    try:
        with socket.create_connection((host, puerto), timeout=8) as s, ctx.wrap_socket(s, server_hostname=nombre):
            return {"rechazada": False, "detalle": "la conexión se aceptó"}
    except ssl.SSLError as error:
        return {"rechazada": True, "detalle": str(error)[:160]}
    except (OSError, ValueError) as error:
        return {"rechazada": True, "detalle": f"{type(error).__name__}: {str(error)[:140]}"}


def sc1(host):
    return {entrada: {nombre: negociar(host, puerto, v) for nombre, v, _ in VERSIONES} for entrada, puerto in ENTRADAS}


def sc2(k, host):
    lista = nodos(k)
    ip = next((n["ip"] for n in lista if n["plano_de_control"]), None)
    datos = {"certificados": {e: certificado(host, p) for e, p in ENTRADAS}, "negativos": {}, "wafs": {}}
    ca = k.json("get", "configmap", "ca-interna").get("data", {}).get("ca.crt")
    with carpeta_privada("ig-sc-") as privado:
        for entrada, puerto in ENTRADAS:
            if ip:
                datos["negativos"][f"{entrada}: por IP ({ip}) en vez del nombre"] = conexion_falla(
                    ip, puerto, contexto_tls(), ip)
            if ca:
                (privado / "ca.crt").write_text(ca, encoding="utf-8")
                datos["negativos"][f"{entrada}: cliente que solo confía en otra CA"] = conexion_falla(
                    host, puerto, contexto_tls(ca=str(privado / "ca.crt")), host)
    for waf, proxy in WAFS:
        config = k.json("get", "configmap", f"{waf}-config").get("data", {})
        con_ca = k("exec", f"deployment/{waf}", "--", "curl", "-sS", "-o", "/dev/null", "-m", "8", "-w",
                   "%{http_code} %{ssl_verify_result}", "--cacert", "/etc/nginx/upstream-ca/ca.crt",
                   f"https://{proxy}:8443/health", check=False, timeout=40).strip()
        sin_ca = k("exec", f"deployment/{waf}", "--", "sh", "-c",
                   f"curl -sS -o /dev/null -m 8 https://{proxy}:8443/health; echo salida=$?", check=False,
                   timeout=40).strip()
        datos["wafs"][waf] = {
            "config": {c: config.get(c) for c in ("BACKEND", "PROXY_SSL", "PROXY_SSL_VERIFY", "PROXY_SSL_SERVER_NAME",
                                                   "PROXY_SSL_CA_CERT_FILE", "PROXY_SSL_PROTOCOLS", "SSL_PROTOCOLS")},
            "con_ca": con_ca, "sin_ca": sin_ca.splitlines()[-1] if sin_ca else "",
        }
    return datos


def sc3(k, host, cuenta):
    marca = uuid.uuid4().hex
    control = uuid.uuid4().hex
    desde = ahora()
    claro = []
    for descripcion, puerto, metodo, ruta, cuerpo in (
            ("página por HTTP (30080)", PUERTO_HTTP, "GET", f"/?canal={marca}", None),
            ("API por HTTP (30080)", PUERTO_HTTP, "GET", f"/api/health?canal={marca}", None),
            ("login por HTTP (30080)", PUERTO_HTTP, "POST", f"/api/auth/login?canal={marca}",
             {"username": "x", "password": "y"}),
            ("HTTP en claro al puerto TLS web (30443)", 30443, "GET", f"/api/health?canal={marca}", None),
            ("HTTP en claro a la entrada móvil (30444)", PUERTO_MOVIL, "GET", f"/health?canal={marca}", None)):
        r = peticion(host, puerto, metodo, ruta, cuerpo, tls=False, timeout=8)
        claro.append({"descripcion": descripcion, "estado": r["estado"], "error": r["error"],
                      "ubicacion": r["cabeceras"].get("location", ""), "cuerpo": r["cuerpo"][:120].decode("latin-1")})
    segura = peticion(host, 30443, "GET", f"/api/profile/me?canal={control}", cabeceras={"Cookie": "session=x"})
    hsts = {e: peticion(host, p, "GET", "/api/health" if e == "web" else "/health")["cabeceras"]
            .get("strict-transport-security") for e, p in ENTRADAS}
    login = peticion(host, 30443, "POST", "/api/auth/login", {"username": cuenta["usuario"], "password": cuenta["clave"]})
    cookie = next((c for c in login["set_cookie"] if c.lower().startswith("session=")), "")
    atributos = [a.strip().lower() for a in cookie.split(";")[1:]]
    time.sleep(3)
    vistos = {"marca": [], "control": []}
    for despliegue in ("reverse-proxy-web", "reverse-proxy-mobile", "api-gateway-component", "api-gateway-mobile"):
        # Por etiqueta y no por Deployment: «logs deployment/x» lee un solo Pod y el gateway web tiene 3.
        registro = k("logs", "-l", f"app.kubernetes.io/name={despliegue}", "--prefix", "--tail=-1",
                     f"--since-time={rfc3339(desde)}", "--max-log-requests=10", check=False, timeout=60)
        if marca in registro:
            vistos["marca"].append(despliegue)
        if control in registro:
            vistos["control"].append(despliegue)
    return {"claro": claro, "control_https": segura["estado"], "vistos": vistos, "hsts": hsts,
            "cookie": {"presente": bool(cookie), "secure": "secure" in atributos, "httponly": "httponly" in atributos,
                       "samesite": next((a.split("=", 1)[1] for a in atributos if a.startswith("samesite=")), None)}}


def ensayo(args):
    contexto = args.contexto or contexto_activo()
    k = Kube(contexto)
    origen = origen_del_cluster(k)
    host = host_de(origen)
    print(f"Contexto: {contexto}\nEntrada:  {origen}")
    confirmar(args, "El ensayo negocia TLS con las entradas, envía HTTP en claro y lee los registros del borde. "
                    "No cambia nada en el clúster.")
    carpeta = nueva_carpeta("canal-seguro")
    meta = {"inicio": ahora().isoformat(), "contexto": contexto, "origen": origen, "openssl": ssl.OPENSSL_VERSION}
    guardar(carpeta, meta)

    def cuerpo():
        cuenta = pedir_cuenta(host, "Cuenta de prueba (solo para revisar la cookie de sesión)")
        print("SC1: versiones de TLS...")
        guardar(carpeta, sc1(host), "sc1.json")
        print("SC2: certificados...")
        guardar(carpeta, sc2(k, host), "sc2.json")
        print("SC3: HTTP en claro, HSTS y cookie...")
        guardar(carpeta, sc3(k, host, cuenta), "sc3.json")

    codigo = correr_protegido(carpeta, meta, cuerpo)
    print("\nInforme:", informe(carpeta))
    return codigo


# ---------------------------------------------------------------- análisis

def criterios(d1, d2, d3):
    lista = []
    if d1:
        viejas = [(e, v, r) for e, vs in d1.items() for v, r in vs.items() if v in ("TLS 1.0", "TLS 1.1")]
        nuevas = [(e, v, r) for e, vs in d1.items() for v, r in vs.items() if v in ("TLS 1.2", "TLS 1.3")]
        evaluables = [x for x in viejas if x[2]["resultado"] != "no evaluable"]
        lista.append(("SC1: TLS 1.0 y 1.1 rechazados en ambas entradas",
                      veredicto(all(r["resultado"] == "rechazada" for _, _, r in evaluables), bool(evaluables))
                      if evaluables else "No evaluado",
                      f"{sum(r['resultado'] == 'rechazada' for _, _, r in viejas)} de {len(viejas)} rechazadas"
                      + ("" if len(evaluables) == len(viejas) else " (este cliente no ofrece alguna versión vieja)")))
        lista.append(("SC1: TLS 1.2 y 1.3 aceptados en ambas entradas",
                      veredicto(all(r["resultado"] == "aceptada" for _, _, r in nuevas), bool(nuevas)),
                      " · ".join(f"{e}: " + ", ".join(f"{v} {r['resultado']}" for e2, v, r in nuevas if e2 == e)
                                 for e in d1)))
    if d2:
        certs = d2["certificados"]
        lista.append(("SC2: el certificado público es de confianza, con el nombre de PC-A y vigente",
                      veredicto(all(c["dias"] > 0 for c in certs.values())),
                      " · ".join(f"{e}: {c['emisor']}, vence en {c['dias']} días" for e, c in certs.items())))
        negativos = d2["negativos"]
        lista.append(("SC2: el cliente rechaza un certificado con otro nombre o de otra CA",
                      veredicto(negativos and all(n["rechazada"] for n in negativos.values()), bool(negativos)),
                      f"{sum(n['rechazada'] for n in negativos.values())} de {len(negativos)} conexiones rechazadas"))
        wafs = d2["wafs"]
        ok_cfg = all(w["config"].get("PROXY_SSL_VERIFY") == "on" and w["config"].get("PROXY_SSL_SERVER_NAME") == "on"
                     and w["config"].get("PROXY_SSL_CA_CERT_FILE") for w in wafs.values())
        ok_vivo = all(w["con_ca"].startswith("200 0") and "salida=0" not in w["sin_ca"] for w in wafs.values())
        lista.append(("SC2: cada WAF verifica el certificado de su proxy con la CA interna y SNI",
                      veredicto(ok_cfg and ok_vivo, bool(wafs)),
                      " · ".join(f"{n}: con la CA «{w['con_ca']}», sin ella {w['sin_ca']}" for n, w in wafs.items())))
    if d3:
        claro = d3["claro"]
        redirige = [c for c in claro if "30080" in c["descripcion"]]
        lista.append(("SC3: HTTP al 30080 se redirige a HTTPS sin procesarse",
                      veredicto(all(c["estado"] in (301, 302, 307, 308) and c["ubicacion"].startswith("https://")
                                    for c in redirige), bool(redirige)),
                      ", ".join(str(c["estado"]) for c in redirige)
                      + ("; Location siempre https://" if all(c["ubicacion"].startswith("https://") for c in redirige)
                         else "; alguna Location no es https://")))
        tls = [c for c in claro if "30080" not in c["descripcion"]]
        lista.append(("SC3: HTTP en claro a los puertos TLS se rechaza (400 o cierre)",
                      veredicto(all(c["estado"] in (0, 400, 497) for c in tls), bool(tls)),
                      " · ".join(f"{c['descripcion'].split('(')[-1].rstrip(')')}: {c['estado'] or 'cerrada'}"
                                 for c in tls)))
        lista.append(("SC3: 0 peticiones HTTP llegaron a los proxies o gateways (marca única en los registros)",
                      veredicto(not d3["vistos"]["marca"] and bool(d3["vistos"]["control"])),
                      f"marca HTTP vista en: {', '.join(d3['vistos']['marca']) or 'ninguno'} · control HTTPS visto en: "
                      f"{', '.join(d3['vistos']['control']) or 'ninguno'}"))
        cookie = d3["cookie"]
        lista.append(("SC3: cookie de sesión Secure, HttpOnly y SameSite=Lax; HSTS en HTTPS",
                      veredicto(cookie["secure"] and cookie["httponly"] and (cookie["samesite"] or "").lower() == "lax"
                                and all(d3["hsts"].values()), cookie["presente"]),
                      f"Secure {'sí' if cookie['secure'] else 'no'} · HttpOnly {'sí' if cookie['httponly'] else 'no'} · "
                      f"SameSite {cookie['samesite']} · HSTS: "
                      + ", ".join(f"{e} {'sí' if v else 'no'}" for e, v in d3["hsts"].items())))
    for datos, parte in ((d1, "SC1: versiones de TLS"), (d2, "SC2: certificados"), (d3, "SC3: HTTP en claro y cookie")):
        if not datos:
            lista.append((parte, "Sin datos", "Esta parte no llegó a correr."))
    return lista


# ---------------------------------------------------------------- PDF

def informe(carpeta):
    carpeta = Path(carpeta).resolve()
    meta = cargar(carpeta / "metadatos.json")
    d1, d2, d3 = cargar(carpeta / "sc1.json"), cargar(carpeta / "sc2.json"), cargar(carpeta / "sc3.json")
    ruta = carpeta / "informe-canal-seguro.pdf"
    fecha = meta.get("inicio", "")[:19].replace("T", " ")
    pdf = Pdf(ruta, f"InsightfulGames · Canal seguro en K3s · {fecha} UTC")
    encabezado(pdf, "Escenarios de seguridad: Secure Channel (SC1, SC2 y SC3)",
               "InsightfulGames · Prototipo 4 · HTTPS y WSS con certificado público, TLS interno y Tailscale", [
                   fila_fecha(meta),
                   ["Contexto de kubectl", meta.get("contexto", "")],
                   ["Entradas", f"{meta.get('origen', '')} (web), 30444 (móvil) y 30080 (HTTP, solo redirige)"],
                   ["Cliente TLS", meta.get("openssl", "—")],
               ], meta)
    tabla_escenario(pdf, [
        ("Fuente", "SC1: atacante que observa la red entre un cliente y PC-A. SC2: atacante con su propio "
                   "certificado. SC3: cliente que usa HTTP en claro."),
        ("Estímulo", "SC1: negociar versiones viejas de TLS. SC2: conexiones con un certificado de otro nombre u otra "
                     "CA. SC3: peticiones a http://<PC-A>:30080 y HTTP sin TLS a las entradas."),
        ("Artefacto", "waf-web y waf-mobile, reverse proxies, clientes y el túnel de Tailscale."),
        ("Entorno", "Operación normal en el clúster K3s."),
        ("Respuesta", "Tráfico cifrado de extremo a extremo; se rechazan los certificados inválidos; HTTP web se "
                      "redirige a HTTPS y la entrada móvil rechaza HTTP."),
        ("Medida", "Solo TLS 1.2/1.3; 100 % de certificados inválidos rechazados; 0 peticiones HTTP reenviadas a "
                   "los servicios internos."),
    ])
    tabla_criterios(pdf, criterios(d1, d2, d3))
    if d1:
        filas = [["Entrada", *[v for v, _, _ in VERSIONES]]]
        fondos = {}
        for i, (entrada, versiones) in enumerate(d1.items(), 1):
            fila = [entrada]
            for j, (v, _, debe) in enumerate(VERSIONES, 1):
                r = versiones.get(v, {})
                fila.append(f"{r.get('resultado', '—')}\n{r.get('detalle', '')[:60]}" if r.get("resultado") == "aceptada"
                            else r.get("resultado", "—"))
                bien = r.get("resultado") == ("aceptada" if debe else "rechazada")
                fondos[(i, j)] = "#DCEFD9" if bien else "#ECE9E2" if r.get("resultado") == "no evaluable" else "#F6D5D2"
            filas.append(fila)
        anchos = [0.1, 0.18, 0.18, 0.27, 0.27]
        pdf.bloque("SC1 · Versiones de TLS negociadas", pdf.alto_tabla(filas, anchos, size=7.4))
        pdf.tabla(filas, anchos, size=7.4, fondos=fondos)
    if d2:
        filas = [["Prueba", "Resultado", "Detalle"]]
        for entrada, c in d2["certificados"].items():
            filas.append([f"certificado público ({entrada})", "válido", f"{c['emisor']} · {', '.join(c['nombres'])} · "
                                                                       f"vence {c['vence'][:10]}"])
        for nombre, n in d2["negativos"].items():
            filas.append([nombre, "rechazada" if n["rechazada"] else "aceptada", n["detalle"]])
        for waf, w in d2["wafs"].items():
            filas.append([f"{waf} → {w['config'].get('BACKEND')}", f"con CA: {w['con_ca']}",
                          f"sin la CA: {w['sin_ca']} · verify {w['config'].get('PROXY_SSL_VERIFY')} · SNI "
                          f"{w['config'].get('PROXY_SSL_SERVER_NAME')} · {w['config'].get('PROXY_SSL_PROTOCOLS')}"])
        anchos = [0.32, 0.16, 0.52]
        pdf.bloque("SC2 · Certificados", pdf.alto_tabla(filas, anchos, size=7.4),
                   "«con CA: 200 0» es la respuesta del proxy y el resultado de verificación de curl (0 = válido).")
        pdf.tabla(filas, anchos, size=7.4)
    if d3:
        filas = [["Petición en claro", "HTTP", "Location / cuerpo"]]
        for c in d3["claro"]:
            filas.append([c["descripcion"], str(c["estado"] or "cerrada"), c["ubicacion"] or c["cuerpo"][:70]])
        anchos = [0.36, 0.1, 0.54]
        pdf.bloque("SC3 · HTTP en claro", pdf.alto_tabla(filas, anchos, size=7.4))
        pdf.tabla(filas, anchos, size=7.4)
    notas(pdf, [
        "Todas las conexiones del ensayo verifican el certificado y el nombre: ninguna desactiva la verificación.",
        "La prueba negativa de cambiar el certificado del proxy por uno de otra CA exige recrearlo; aquí se comprueba "
        "en su lugar que el WAF no conecta sin la CA interna.",
        "Entre nodos, además, todo el tráfico viaja dentro de los túneles WireGuard de Tailscale.",
        "La marca única de SC3 se busca en los registros de acceso; la petición HTTPS de control debe aparecer.",
    ], meta, carpeta)
    pdf.cerrar()
    return ruta


if __name__ == "__main__":
    raise SystemExit(principal(__doc__, ensayo, informe))
