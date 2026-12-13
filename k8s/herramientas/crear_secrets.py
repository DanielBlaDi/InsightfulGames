"""Crea en el clúster los Secrets de la aplicación a partir del .env, sin escribir ningún valor en disco ni en pantalla.

    python k8s/herramientas/crear_secrets.py --env .env --env .env.k3s                          # solo comprueba
    python k8s/herramientas/crear_secrets.py --env .env --env .env.k3s --aplicar --contexto <contexto>

Por defecto NO contacta el clúster: dice qué Secrets crearía, con qué claves, y qué variables faltan. Con --aplicar usa
`kubectl create`, que falla si el Secret ya existe: nunca sustituye una credencial en uso. Los valores viajan por la
entrada estándar, no como argumentos (no aparecen en `ps` ni en el historial).

Las claves y plantillas salen de los tres secrets.example.yaml. Los keyfile de MongoDB y la cookie de Erlang de RabbitMQ,
que no están en el .env, se generan al azar al aplicar.
"""

import argparse
import json
import re
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

import yaml

K8S = Path(__file__).resolve().parents[1]
# Las plantillas de los dos MongoDB usan nombres genéricos: clave del Secret -> variable del .env
MONGO = {"MONGO_ROOT_USERNAME": "MONGO_ROOT_USERNAME", "MONGO_ROOT_PASSWORD": "MONGO_ROOT_PASSWORD"}
APP = {"mongo-credentials": "MONGO", "mongo-analysis-credentials": "MONGO_ANALYSIS"}
# Estas claves se insertan en SQL o en archivos de configuración: solo se admiten caracteres que no exigen escapado.
# Secrets que no salen del .env: Secret -> (clave, bytes al azar). En hexadecimal ocupan el doble: 756 caracteres para
# MongoDB (máximo 1024) y 64 para la cookie de Erlang (máximo 255).
ALEATORIOS = {"mongo-keyfile": ("keyfile", 378), "mongo-analysis-keyfile": ("keyfile", 378),
              "rabbitmq-erlang-cookie": ("cookie", 32)}
SIMPLES = {"MYSQL_REPLICATION_USER", "MYSQL_REPLICATION_PASSWORD", "POSTGRES_REPLICATION_USER",
           "POSTGRES_REPLICATION_PASSWORD"}


def leer_env(rutas):
    env = {}
    for ruta in rutas:
        for linea in Path(ruta).read_text(encoding="utf-8-sig").splitlines():
            linea = linea.strip()
            if not linea or linea.startswith("#") or "=" not in linea:
                continue
            k, v = linea.split("=", 1)
            v = v.strip()
            if len(v) > 1 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            env[k.strip()] = v
    return env


def plantillas():
    for archivo in ("secrets.example.yaml", "mongo/secrets.example.yaml", "mongo-analysis/secrets.example.yaml"):
        for d in yaml.safe_load_all((K8S / archivo).read_text(encoding="utf-8")):
            if not d:
                continue
            nombre, datos = d["metadata"]["name"], d["stringData"]
            if nombre in APP:
                p = APP[nombre]
                datos = {**{k: f"<{v}>" for k, v in MONGO.items()}, "MONGO_APP_DATABASE": f"<{p}_DATABASE>",
                         "MONGO_APP_USERNAME": f"<{p}_USER>", "MONGO_APP_PASSWORD": f"<{p}_PASSWORD>"}
            elif nombre in ALEATORIOS:
                clave, n = ALEATORIOS[nombre]
                datos = {clave: n}
            yield nombre, datos


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", action="append", required=True, help="archivo de variables (se puede repetir)")
    ap.add_argument("--aplicar", action="store_true")
    ap.add_argument("--contexto", help="contexto de kubectl (obligatorio con --aplicar)")
    a = ap.parse_args()
    if a.aplicar and not a.contexto:
        ap.error("--aplicar exige --contexto")

    env, problemas, objetos = leer_env(a.env), set(), []
    for nombre, datos in plantillas():
        valores = {}
        for clave, plantilla in datos.items():
            if isinstance(plantilla, int):
                valores[clave] = secrets.token_hex(plantilla)
                continue
            es_url = "://" in plantilla

            def valor(m):
                v = env.get(m[1], "")
                if not v:
                    problemas.add(f"falta {m[1]}")
                elif m[1] in SIMPLES and not re.fullmatch(r"[A-Za-z0-9_]+", v):
                    problemas.add(f"{m[1]}: solo letras, números y guion bajo")
                return quote(v, safe="") if es_url else v
            valores[clave] = re.sub(r"<([A-Z_]+)>", valor, plantilla)
        print(f"{nombre:32} {', '.join(valores)}")
        objetos.append({"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "stringData": valores,
                        "metadata": {"name": nombre, "namespace": "insightfulgames"}})
    if 0 < len(env.get("JWT_SECRET", "").encode()) < 32:
        problemas.add("JWT_SECRET: menos de 32 bytes")
    if problemas:
        print("\nNo se puede continuar:\n  " + "\n  ".join(sorted(problemas)))
        return 1
    if not a.aplicar:
        print("\nTodo completo. No se ha contactado ningún clúster (falta --aplicar).")
        return 0
    fallos = 0
    for o in objetos:
        r = subprocess.run(["kubectl", "--context", a.contexto, "create", "-f", "-"], input=json.dumps(o), text=True)
        fallos += r.returncode != 0
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
