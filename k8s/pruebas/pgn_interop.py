"""Verifica el intercambio PGN detrás del WAF web en un clúster de laboratorio."""

import argparse
from collections import deque
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import subprocess
from time import monotonic, sleep
from uuid import uuid4

import chess
import chess.pgn
import httpx

from service_discovery import NAMESPACE, ORIGIN, ROOT


CORPUS = ROOT / "backend/api-gateway/escenarios/pgn/validos"


def private_token(path):
    path = path.resolve()
    if path.is_relative_to(ROOT) or path.stat().st_mode & 0o777 != 0o600:
        raise ValueError("La sesión debe estar fuera del repositorio y tener permisos 0600")
    token = json.loads(path.read_text())["token"]
    if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
        raise ValueError("Formato de sesión inválido")
    return token


def confirm_lab(context, origin):
    def get(kind, name):
        return json.loads(subprocess.check_output([
            "kubectl", "--context", context, "-n", NAMESPACE, "--request-timeout=10s",
            "get", kind, name, "-o", "json",
        ], text=True))

    if get("namespace", NAMESPACE)["metadata"].get("labels", {}).get("testing.insightfulgames/pgn") != "true":
        raise ValueError("El clúster debe estar designado explícitamente como laboratorio PGN")
    if origin not in get("configmap", "insightfulgames-acceso")["data"]["WS_ALLOWED_ORIGINS"].split(","):
        raise ValueError("El origen HTTPS no corresponde al laboratorio")


def run(owner, other, evidence):
    requests = deque()

    def import_pgn(payload, headers=None):
        # La prueba verifica el formato, con cuatro solicitudes por ventana para la misma cuenta.
        if len(requests) == 4:
            sleep(max(0, 65 - (monotonic() - requests.popleft())))
        requests.append(monotonic())
        return owner.post("/games/import", json=payload, headers=headers)

    def record(name, ok, **extra):
        evidence.append({"prueba": name, "ok": ok, **extra})

    def snapshot(path):
        response = owner.get(path)
        return response.json() if response.status_code == 200 else None

    baseline = snapshot("/stats/me")
    if baseline is None:
        raise RuntimeError("No se pudo leer la línea base de estadísticas")

    first = None
    shortest = None
    for file in sorted(CORPUS.glob("*.pgn")):
        text = file.read_text(encoding="utf-8-sig")
        original = chess.pgn.read_game(io.StringIO(text))
        payload = {"pgn": text}
        idem = {"Idempotency-Key": str(uuid4())}
        response = import_pgn(payload, idem)
        record(file.name, response.status_code == 201, status=response.status_code)
        if response.status_code == 201:
            game = response.json()
            game_id = game["gameId"]
            first = first or game_id
            candidate = (len(game["moves"]), game_id)
            shortest = candidate if shortest is None else min(shortest, candidate)
            path = f"/games/{game_id}/pgn"
            actual = owner.get(path)
            exported = chess.pgn.read_game(io.StringIO(actual.text)) if actual.status_code == 200 else None
            aligned = (exported is not None and not exported.errors
                       and not original.errors and original.headers["Result"] == exported.headers["Result"]
                       and list(original.mainline_moves()) == list(exported.mainline_moves())
                       and original.end().board().fen() == exported.end().board().fen())
            record(f"ida_vuelta/{file.name}", bool(aligned and game["status"] == "finished" and game["mode"] == "imported"
                   and chess.Board(game["fen"]).fen() == original.end().board().fen()), status=actual.status_code)
            replay = import_pgn(payload, idem)
            record(f"idempotencia/{file.name}", replay.status_code == 200
                   and replay.json().get("gameId") == game_id, status=replay.status_code)

    history = snapshot("/games?limit=20")
    for name, pgn in (
        ("ilegal", '[Result "1-0"]\n\n1. Ke3 1-0'),
        ("sin_resultado_final", '[Result "1-0"]\n\n1. e4'),
        ("resultado_contradictorio", '[Result "0-1"]\n\n1. e4 1-0'),
    ):
        bad = import_pgn({"pgn": pgn})
        record(name, bad.status_code == 400 and bad.json().get("error", {}).get("code") == "VALIDATION_ERROR",
               status=bad.status_code)
    record("historial_tras_rechazo", history is not None and history == snapshot("/games?limit=20"))
    if first:
        path = f"/games/{first}/pgn"
        private = other.get(path)
        record("privado", private.status_code == 404, status=private.status_code)
        state = snapshot(f"/games/{first}")
        if state is not None:
            change = owner.patch(f"/games/{first}/visibility", json={"visibility": "shared", "expectedVersion": state["version"]})
            public = other.get(path)
            record("compartido", change.status_code == 200 and public.status_code == 200, status=public.status_code)
        else:
            record("compartido", False)
        job = owner.post("/tutor/analyses", json={"gameId": shortest[1], "language": "es", "detailLevel": "standard"})
        done = False
        if job.status_code in (200, 201, 202):
            job_id = job.json()["analysisId"]
            until = monotonic() + 180
            while monotonic() < until:
                sleep(2)
                state = snapshot(f"/tutor/analyses/{job_id}")
                if state and state.get("status") in ("completed", "failed"):
                    done = state["status"] == "completed" and owner.get(f"/tutor/analyses/{job_id}/result").status_code == 200
                    break
        record("tutor", done, status=job.status_code)
    sleep(5)
    record("estadisticas_sin_cambios", baseline == snapshot("/stats/me"))
    return all(item["ok"] for item in evidence)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--execute", action="store_true")
    cli.add_argument("--test-context")
    cli.add_argument("--origin")
    cli.add_argument("--session", type=Path)
    cli.add_argument("--other-session", type=Path)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    if not args.execute:
        print(f"Plan local: {len(list(CORPUS.glob('*.pgn')))} PGN, ida y vuelta, rechazos, visibilidad, Tutor y estadísticas.")
        return 0
    if not (ORIGIN.fullmatch(args.origin or "") and args.test_context and args.session and args.other_session and args.output):
        cli.error("Indique contexto de laboratorio, origen HTTPS, dos sesiones privadas y archivo de resultados")
    output = args.output.resolve()
    if output.exists() or not output.is_relative_to(ROOT / "out"):
        cli.error("Use un archivo nuevo bajo out/")
    confirm_lab(args.test_context, args.origin)
    tokens = [private_token(args.session), private_token(args.other_session)]
    if tokens[0] == tokens[1]:
        cli.error("El ensayo necesita dos cuentas distintas")
    samples = []
    utc = datetime.now(timezone.utc).isoformat()
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        options = {"base_url": args.origin + "/api", "timeout": 20, "trust_env": False}
        with httpx.Client(**options, cookies={"session": tokens[0]}) as owner:
            with httpx.Client(**options, cookies={"session": tokens[1]}) as other:
                return 0 if run(owner, other, samples) else 1
    finally:
        with output.open("x", encoding="utf-8") as file:
            json.dump({"utc": utc, "pruebas": samples}, file, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
