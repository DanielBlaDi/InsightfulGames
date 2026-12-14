"""Verifica el contrato autenticado con cuentas sintéticas y el borde real de un laboratorio."""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
from time import monotonic, sleep
from urllib.parse import urlsplit

import httpx

from pgn_interop import private_token
from service_discovery import NAMESPACE, ORIGIN, ROOT


PGN = '[Result "0-1"]\n\n1. f3 e5 2. g4 Qh4# 0-1'
GAME = {"mode": "local", "visibility": "private", "timeControl": None}


def confirm_lab(context, origin):
    prefix = ["kubectl", "--context", context, "-n", NAMESPACE, "--request-timeout=10s", "get"]
    namespace = json.loads(subprocess.check_output([*prefix, "namespace", NAMESPACE, "-o", "json"]))
    config = json.loads(subprocess.check_output([*prefix, "configmap", "insightfulgames-acceso", "-o", "json"]))
    if (namespace["metadata"].get("labels", {}).get("testing.insightfulgames/security") != "true"
            or origin not in config["data"]["WS_ALLOWED_ORIGINS"].split(",")):
        raise ValueError("Se requiere el origen del clúster aislado marcado para el ensayo de seguridad")


def run(web, mobile, other, replicas, evidence):
    def check(name, ok, response, **extra):
        evidence.append({"prueba": name, "ok": ok, "status": response.status_code, **extra})
        return ok

    def rejection(name, response):
        retry = response.headers.get("Retry-After", "")
        valid_retry = retry.isascii() and retry.isdigit() and 1 <= int(retry) <= 60
        try:
            payload = response.json() if response.status_code == 429 else None
        except ValueError:
            payload = None
        error = payload.get("error") if isinstance(payload, dict) else None
        ok = isinstance(error, dict) and error.get("code") == "RATE_LIMIT_EXCEEDED" and valid_retry
        check(name, ok, response, retry_after_s=int(retry) if valid_retry else None)
        return int(retry) if ok else None

    # Con tres reenvíos locales hay una creación en cada Pod web más una en cada entrada HTTPS.
    sources = [web, *replicas, mobile] if replicas else [web, mobile, web, mobile, web]
    started = monotonic()
    created = []
    for index, client in enumerate(sources, 1):
        result = client.post("/games", json=GAME)
        if check(f"creacion/{index}", result.status_code == 201, result):
            created.append(result.json()["gameId"])
    retry = rejection("sexta_creacion_web", web.post("/games", json=GAME))
    retry_deadline = monotonic() + retry + 1 if retry is not None else None
    rejection("mismo_cupo_movil", mobile.post("/games", json=GAME))
    alternate = other.post("/games", json=GAME)
    check("otro_usuario", alternate.status_code == 201, alternate)
    if created:
        private = other.get(f"/games/{created[0]}")
        check("visibilidad_privada", private.status_code == 404, private)

    imported = web.post("/games/import", json={"pgn": PGN})
    if check("pgn_cupo_independiente", imported.status_code == 201, imported):
        game = imported.json()["gameId"]
        exported = web.get(f"/games/{game}/pgn")
        check("descarga_pgn", exported.status_code == 200, exported)
        for index in range(1, 6):
            result = web.post("/tutor/analyses", json={"gameId": game})
            check(f"tutor/{index}", result.status_code in (200, 201, 202), result)
        rejection("sexto_analisis", web.post("/tutor/analyses", json={"gameId": game}))

    check_path = "/internal/auth/quota/create-game"
    for name, client in (("web", web), ("movil", mobile)):
        private_route = client.post(check_path)
        check(f"ruta_interna/{name}", private_route.status_code in (403, 404), private_route)

    if retry_deadline is not None:
        sleep(max(0, retry_deadline - monotonic()))
        restored = mobile.post("/games", json=GAME)
        check("renovacion", restored.status_code == 201, restored, elapsed_s=round(monotonic() - started, 3))
    return bool(evidence) and all(test["ok"] for test in evidence)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--execute", action="store_true")
    cli.add_argument("--test-context")
    cli.add_argument("--origin")
    cli.add_argument("--session", type=Path)
    cli.add_argument("--other-session", type=Path)
    cli.add_argument("--replica-port", type=int, action="append", default=[])
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    if not args.execute:
        print("Plan: cinco creaciones, rechazo compartido, otra cuenta, Tutor, PGN, visibilidad y renovación.")
        return 0
    if not (ORIGIN.fullmatch(args.origin or "") and args.test_context and args.session and args.other_session and args.output):
        cli.error("Indique el contexto de laboratorio, origen, dos sesiones privadas y la ruta de resultados")
    ports = args.replica_port
    if ports and (len(set(ports)) != 3 or len(ports) != 3 or not all(1024 <= port <= 65535 for port in ports)):
        cli.error("Indique los tres puertos loopback, uno por réplica web, u omita los reenvíos")
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "out") or output.exists():
        cli.error("Use un archivo nuevo bajo out/")
    confirm_lab(args.test_context, args.origin)
    token, alternate = private_token(args.session), private_token(args.other_session)
    if token == alternate:
        cli.error("Use dos usuarios de prueba distintos")
    tls = {"timeout": 20, "trust_env": False}
    evidence = []
    try:
        with ExitStack() as stack:
            add = stack.enter_context
            web = add(httpx.Client(base_url=args.origin + "/api", cookies={"session": token}, **tls))
            mobile = add(httpx.Client(base_url=f"https://{urlsplit(args.origin).hostname}:30444",
                                      headers={"Authorization": f"Bearer {token}"}, **tls))
            other = add(httpx.Client(base_url=args.origin + "/api", cookies={"session": alternate}, **tls))
            replicas = [add(httpx.Client(base_url=f"http://127.0.0.1:{port}",
                                         headers={"Authorization": f"Bearer {token}"}, **tls)) for port in ports]
            return 0 if run(web, mobile, other, replicas, evidence) else 1
    finally:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as file:
            json.dump({"utc": datetime.now(timezone.utc).isoformat(), "replicas_directas": len(ports), "pruebas": evidence},
                      file, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
