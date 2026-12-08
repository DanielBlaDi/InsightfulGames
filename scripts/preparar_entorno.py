"""Prepara el entorno de desarrollo: completa .env, crea los certificados internos y revisa el certificado público.

Lo ejecutan iniciar.ps1 e iniciar.sh dentro de un contenedor de un solo uso (scripts/Dockerfile.preparar), así que
no hace falta Python en el equipo. También se puede correr directo:

    pip install cryptography
    python scripts/preparar_entorno.py [--ip-lan 192.168.0.14]

.env
  - Si no existe, se crea a partir de .env.example, con sus comentarios.
  - Si existe, NUNCA cambia un valor que ya tenga: solo completa las claves vacías o ausentes, en este orden:
    el valor por defecto de .env.example; un secreto aleatorio (JWT_SECRET y las contraseñas); o, para
    WS_ALLOWED_ORIGINS, el origen https://localhost:<FRONTEND_HTTPS_PORT>.
  - --ip-lan agrega https://<ip>:<FRONTEND_HTTPS_PORT> a WS_ALLOWED_ORIGINS, para abrir la web desde otro equipo.
  - Nunca imprime los secretos.
Certificados
  - certs/internal: CA interna y certificados de los reverse proxies, con generar_certs_internos.py, que no
    sobrescribe nada.
  - certs/edge: lo genera mkcert en el equipo (iniciar.*), porque su CA tiene que instalarse allí. Aquí solo se
    comprueba que lo firmó la CA de certs/ca-desarrollo.crt, que cubre los nombres necesarios y que no caducó.
Con HOST_UID y HOST_GID (iniciar.sh en Linux y macOS) los archivos quedan a nombre de ese usuario y no de root.

Salida: 0 si todo está listo; 1 si falta algo en .env; 3 si el certificado público no sirve (el mensaje dice cómo
arreglarlo).
"""

import argparse
import datetime as dt
import os
import re
import secrets
import string
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
ENV = RAIZ / ".env"
EJEMPLO = RAIZ / ".env.example"
CERTS = RAIZ / "certs"
CA_DESARROLLO = CERTS / "ca-desarrollo.crt"
GENERAR_INTERNOS = RAIZ / "backend" / "reverse-proxy" / "secure-channel" / "generar_certs_internos.py"

# Longitud de cada secreto. Solo letras y dígitos: sirven tal cual en URIs de conexión y en líneas de comando.
SECRETOS = {
    "JWT_SECRET": 48,  # Auth y los gateways exigen al menos 32 bytes
    "MYSQL_PASSWORD": 24,
    "MYSQL_ROOT_PASSWORD": 24,
    "MONGO_PASSWORD": 24,
    "MONGO_ROOT_PASSWORD": 24,
    "POSTGRES_PASSWORD": 24,
    "MONGO_ANALYSIS_PASSWORD": 24,
    "RABBITMQ_DEFAULT_PASS": 24,
}
ALFABETO = string.ascii_letters + string.digits
LINEA = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")
NOMBRE_HOST = re.compile(r"^[A-Za-z0-9.-]+$")
# Nombres que debe cubrir el certificado público: navegador en el PC y emulador Android (10.0.2.2 = el PC).
NOMBRES_BORDE = ("localhost", "127.0.0.1", "10.0.2.2")


def secreto(n):
    return "".join(secrets.choice(ALFABETO) for _ in range(n))


def vacio(valor):
    return valor is None or valor.strip().strip("\"'") == ""


def leer(path):
    """Devuelve (líneas, {clave: valor}, usa_crlf)."""
    crudo = path.read_bytes()
    lineas = crudo.decode("utf-8-sig").splitlines()
    valores = {}
    for linea in lineas:
        m = LINEA.match(linea)
        if m:
            valores[m.group(1)] = m.group(2).strip()
    return lineas, valores, b"\r\n" in crudo


def origen(host, puerto):
    return f"https://{host}" if str(puerto) == "443" else f"https://{host}:{puerto}"


def completar_env(ips):
    lineas_ej, ejemplo, _ = leer(EJEMPLO)
    claves = [m.group(1) for m in map(LINEA.match, lineas_ej) if m]
    nuevo = not ENV.exists()
    lineas, actuales, crlf = (list(lineas_ej), {}, False) if nuevo else leer(ENV)

    final = {k: v for k, v in actuales.items() if not vacio(v)}
    agregadas = []  # (clave, de dónde salió el valor)
    for clave in claves:
        if clave in final or clave == "WS_ALLOWED_ORIGINS":
            continue
        if not vacio(ejemplo.get(clave)):
            final[clave] = ejemplo[clave]
            agregadas.append((clave, "valor por defecto"))
        elif clave in SECRETOS:
            final[clave] = secreto(SECRETOS[clave])
            agregadas.append((clave, "secreto generado"))

    # WS_ALLOWED_ORIGINS depende del puerto HTTPS de la web: se resuelve al final
    cambiadas = []
    puerto = final.get("FRONTEND_HTTPS_PORT", "8443")
    deseados = [origen(ip, puerto) for ip in ips]
    if "WS_ALLOWED_ORIGINS" in claves:
        if "WS_ALLOWED_ORIGINS" in final:
            presentes = [o.strip() for o in final["WS_ALLOWED_ORIGINS"].split(",") if o.strip()]
            faltan = [o for o in deseados if o not in presentes]
            if faltan:
                final["WS_ALLOWED_ORIGINS"] = ",".join(presentes + faltan)
                cambiadas.append(("WS_ALLOWED_ORIGINS", "se agregó " + ", ".join(faltan)))
        else:
            final["WS_ALLOWED_ORIGINS"] = ",".join([origen("localhost", puerto)] + deseados)
            agregadas.append(("WS_ALLOWED_ORIGINS", f"calculado con FRONTEND_HTTPS_PORT={puerto}"))

    sin_valor = [k for k in claves if vacio(final.get(k))]
    if sin_valor:
        print("No se pudo completar .env. Estas claves no tienen valor por defecto en .env.example ni se generan:")
        for k in sin_valor:
            print(f"  - {k}")
        print("Agrega su valor en .env (o un valor por defecto en .env.example) y vuelve a ejecutar iniciar.")
        sys.exit(1)

    tocadas = {k for k, _ in agregadas} | {k for k, _ in cambiadas}
    if tocadas:
        escritas = set()
        salida = []
        for linea in lineas:
            m = LINEA.match(linea)
            if m and m.group(1) in tocadas:
                salida.append(f"{m.group(1)}={final[m.group(1)]}")
                escritas.add(m.group(1))
            else:
                salida.append(linea)
        pendientes = [k for k in claves if k in tocadas and k not in escritas]
        if pendientes:
            hoy = dt.date.today().isoformat()
            salida += ["", f"# Agregadas por scripts/preparar_entorno.py el {hoy} (nuevas en .env.example)"]
            salida += [f"{k}={final[k]}" for k in pendientes]
        fin = "\r\n" if crlf else "\n"
        ENV.write_bytes((fin.join(salida) + fin).encode("utf-8"))

    if nuevo:
        print(f".env creado con {len(claves)} variables; se generaron {sum(1 for _, o in agregadas if o == 'secreto generado')} secretos.")
    elif tocadas:
        print(".env ya existía. Solo se completó lo que faltaba (no se cambió ningún valor que ya tuviera):")
        for k, o in agregadas + cambiadas:
            print(f"  + {k}  ({o})")
    else:
        print(".env ya estaba completo: no se cambió nada.")

    sobrantes = [k for k in actuales if k not in claves]
    if sobrantes:
        print("Aviso: .env tiene claves que ya no usa compose.yaml (se pueden borrar): " + ", ".join(sobrantes))
    if len(final.get("JWT_SECRET", "")) < 32:
        print("Aviso: JWT_SECRET tiene menos de 32 caracteres; Auth y los gateways no arrancarán.")


def certificados_internos():
    r = subprocess.run([sys.executable, str(GENERAR_INTERNOS)], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout + r.stderr)
        sys.exit(1)
    creados = [l for l in r.stdout.splitlines() if l.startswith(("CA interna creada", "creado:"))]
    if creados:
        print("Certificados internos (WAF -> reverse proxy) creados en certs/internal.")
    else:
        print("Certificados internos (WAF -> reverse proxy): ya existían, no se tocaron.")


def revisar_borde(ips):
    from cryptography import x509

    crt, key = CERTS / "edge" / "tls.crt", CERTS / "edge" / "tls.key"
    if not crt.is_file() or not key.is_file():
        return ["falta certs/edge/tls.crt o certs/edge/tls.key."]
    problemas = []
    cert = x509.load_pem_x509_certificate(crt.read_bytes())
    if CA_DESARROLLO.is_file():
        ca = x509.load_pem_x509_certificate(CA_DESARROLLO.read_bytes())
        try:
            cert.verify_directly_issued_by(ca)
        except Exception:  # noqa: BLE001 (firma, emisor o algoritmo: en todos los casos no lo firmó esta CA)
            problemas.append("certs/edge/tls.crt no lo firmó la CA de mkcert de este equipo "
                             "(¿se copió de otro PC o se reinstaló mkcert?).")
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        nombres = set(san.get_values_for_type(x509.DNSName)) | {str(i) for i in san.get_values_for_type(x509.IPAddress)}
    except x509.ExtensionNotFound:
        nombres = set()
    faltan = [n for n in (*NOMBRES_BORDE, *ips) if n not in nombres]
    if faltan:
        problemas.append("certs/edge/tls.crt no cubre " + ", ".join(faltan) + ".")
    if cert.not_valid_after_utc < dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=7):
        problemas.append(f"certs/edge/tls.crt caduca el {cert.not_valid_after_utc:%Y-%m-%d}.")
    return problemas


def a_nombre_del_usuario():
    uid, gid = os.getenv("HOST_UID"), os.getenv("HOST_GID")
    if not uid or not gid:
        return
    uid, gid = int(uid), int(gid)
    rutas = [ENV, CA_DESARROLLO]
    internos = CERTS / "internal"
    if internos.is_dir():
        rutas.append(internos)
        rutas += list(internos.rglob("*"))
    for ruta in rutas:
        if ruta.exists():
            try:
                os.chown(ruta, uid, gid)
            except OSError:
                pass  # p. ej. un montaje de Windows (Git Bash): ahí el dueño no importa


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ip-lan", action="append", default=[], metavar="IP",
                    help="IP o nombre del PC en la red local (se puede repetir)")
    args = ap.parse_args()
    for ip in args.ip_lan:
        if not NOMBRE_HOST.match(ip):
            sys.exit(f"--ip-lan: '{ip}' no parece una IPv4 ni un nombre de host.")

    completar_env(args.ip_lan)
    certificados_internos()
    a_nombre_del_usuario()

    problemas = revisar_borde(args.ip_lan)
    if problemas:
        print("\nEl certificado público de desarrollo (certs/edge) no sirve:")
        for p in problemas:
            print(f"  - {p}")
        print("Arreglo: vuelve a ejecutar iniciar con -RenovarCertificado (Windows) o --renovar-certificado (macOS/Linux).")
        sys.exit(3)
    print("Certificado público de desarrollo (certs/edge): firmado por la CA de este equipo y con los nombres necesarios.")


if __name__ == "__main__":
    main()
