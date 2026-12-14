"""Ensayo de descubrimiento nativo de Game Logic en un laboratorio K3s."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import re
import signal
import stat
import subprocess
import tempfile
from threading import Event
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import UUID


ROOT = Path(__file__).resolve().parents[2]
LOGIC = "game-logic-component"
WEB = "api-gateway-component"
DELETE_COST = "controller.kubernetes.io/pod-deletion-cost"
NAMESPACE = "insightfulgames"
LIMIT = 5
POLL = 0.25
SELECTOR = f"app.kubernetes.io/name={LOGIC}"
ORIGIN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")
READINESS = """
import json, sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(sys.argv[1], timeout=1) as response:
        data = json.load(response)
        print(response.status == 200 and isinstance(data, dict) and data.get('status') == 'ok')
except (OSError, ValueError, TimeoutError):
    print(False)
"""


def available(slices):
    return {entry["targetRef"]["name"] for item in slices["items"] for entry in item["endpoints"]
            if entry.get("targetRef", {}).get("kind") == "Pod"
            and entry.get("conditions", {}).get("ready") is True
            and entry["conditions"].get("terminating") is not True}


def latency(trigger, observed):
    lower = max(0, observed[0] - trigger[1])
    upper = max(0, observed[1] - trigger[0])
    verdict = "cumple" if upper <= LIMIT else "excede" if lower > LIMIT else "indeterminado"
    return {"min_s": lower, "max_s": upper, "criterio": verdict,
            "estimulo": trigger, "observacion": observed}


def wait_for(observe, seconds, phase):
    until = monotonic() + seconds
    while monotonic() < until:
        result = observe()
        if result:
            return result
        sleep(POLL)
    raise RuntimeError(f"Tiempo de espera agotado en {phase}")


def request(host, port, path, auth, payload=None):
    connection = HTTPSConnection(host, port, timeout=20)
    try:
        headers = {**auth, "Content-Type": "application/json"}
        body = None if payload is None else json.dumps(payload)
        connection.request("GET" if body is None else "POST", path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        return response.status, data if isinstance(data, dict) else {}
    finally:
        connection.close()


def follow(host, port, path, auth, game, stop, samples):
    while not stop.is_set():
        started = monotonic()
        try:
            code, data = request(host, port, path, auth)
            failure = data.get("error")
            contract = failure.get("code") if isinstance(failure, dict) else None
            same_game = code == 200 and data.get("gameId") == game
        except (OSError, HTTPException) as exc:
            code, contract, same_game = 0, type(exc).__name__, False
        samples.append({"start": started, "end": monotonic(), "status": code,
                        "code": contract, "same_game": same_game})
        stop.wait(1)


def successful(samples, start, end):
    return [item for item in samples if item["start"] >= start and item["end"] <= end
            and item["status"] == 200 and item["same_game"]]


def observe_addition(kube, endpoints, gateway, other, started):
    known = None
    last_unhealthy = last_absent = started
    first_healthy = first_present = None

    def sample():
        nonlocal known, last_unhealthy, last_absent, first_healthy, first_present
        if known is None:
            before_pods = monotonic()
            pods = json.loads(kube("get", "pods", "-l", SELECTOR, "-o", "json"))["items"]
            known = next(((p["metadata"]["name"], p["status"]["podIP"]) for p in pods
                          if p["metadata"]["name"] != other and not p["metadata"].get("deletionTimestamp")
                          and p["status"].get("podIP")), None)
            if known is None:
                last_unhealthy = before_pods
        before_health = monotonic()
        if known is not None and first_healthy is None:
            ready = kube("exec", gateway, "-c", "api-gateway", "--", "python", "-c", READINESS,
                         f"http://{known[1]}:8082/ready").strip() == "True"
            if ready:
                first_healthy = (last_unhealthy, monotonic())
            else:
                last_unhealthy = before_health
        begin = monotonic()
        ready = endpoints()
        if known is not None and ready == {other, known[0]}:
            first_present = first_present or (last_absent, monotonic())
        else:
            first_present = None
            last_absent = begin
        if first_present and first_healthy:
            return known[0], latency(first_healthy, first_present)
        return None

    return wait_for(sample, 270, "la incorporación de dos endpoints listos")


def run(context, origin, token, result):
    prefix = ["kubectl", "--context", context, "--namespace", NAMESPACE, "--request-timeout=15s"]

    def kube(*cmd):
        return subprocess.run([*prefix, *cmd], check=True, capture_output=True, text=True, timeout=28).stdout

    def get(*cmd):
        return json.loads(kube("get", *cmd, "-o", "json"))

    def endpoints():
        begin = monotonic()
        ready = available(get("endpointslices", "-l", f"kubernetes.io/service-name={LOGIC}"))
        result["endpoints"].append({"start": begin, "end": monotonic(), "ready": sorted(ready)})
        return ready

    def scale(count):
        kube("scale", f"deployment/{LOGIC}", f"--replicas={count}")

    tag = get("namespace", NAMESPACE)["metadata"].get("labels", {})
    if tag.get("testing.insightfulgames/discovery") != "true":
        raise RuntimeError("Se requiere un clúster aislado con un namespace marcado para el ensayo")
    configs = get("configmap", "insightfulgames-acceso")["data"]
    if origin not in configs["WS_ALLOWED_ORIGINS"].split(","):
        raise RuntimeError("El origen HTTPS no corresponde al clúster indicado")
    deployment = get("deployment", LOGIC)
    prior = deployment["spec"]["replicas"]
    if prior != 3 or deployment["status"].get("availableReplicas") != prior or len(endpoints()) != prior:
        raise RuntimeError("Game Logic debe comenzar con tres réplicas disponibles y tres endpoints listos")
    service = get("service", LOGIC)["spec"]
    if service.get("type") != "ClusterIP" or service.get("clusterIP") in (None, "None"):
        raise RuntimeError("El ensayo necesita un Service ClusterIP estable")
    dns = kube("exec", f"deployment/{WEB}", "-c", "api-gateway", "--", "python", "-c",
               "import socket, sys; print(socket.gethostbyname(sys.argv[1]))", LOGIC).strip()
    if dns != service["clusterIP"]:
        raise RuntimeError("El gateway web no resuelve el Service de Game Logic a su ClusterIP")
    result["dns"] = {"service": LOGIC, "cluster_ip": dns}
    gateway_pods = get("pods", "-l", f"app.kubernetes.io/name={WEB}")["items"]
    gateway = next(p["metadata"]["name"] for p in gateway_pods if not p["metadata"].get("deletionTimestamp")
                   and any(c["type"] == "Ready" and c["status"] == "True" for c in p["status"].get("conditions", [])))
    host = urlsplit(origin).hostname
    cookie = {"Cookie": f"session={token}"}
    bearer = {"Authorization": f"Bearer {token}"}
    status, data = request(host, 30443, "/api/games", cookie,
                           {"mode": "local", "timeControl": None, "visibility": "private"})
    if status != 201:
        raise RuntimeError(f"La creación de la partida de prueba devolvió HTTP {status}")
    game = str(UUID(data["gameId"]))
    stop = Event()
    traffic = result["http"]
    annotated = None

    def criteria(predicate):
        return all(any(predicate(row) for row in rows) for rows in traffic.values())

    def workloads():
        return get("pods", "-l", SELECTOR)["items"]

    with ThreadPoolExecutor(max_workers=2) as workers:
        web = workers.submit(follow, host, 30443, f"/api/games/{game}", cookie, game, stop, traffic["web"])
        mobile = workers.submit(follow, host, 30444, f"/games/{game}", bearer, game, stop, traffic["movil"])
        try:
            baseline = monotonic()
            scale(1)
            one = wait_for(lambda: ready if len(ready := endpoints()) == 1 else None, 90, "la réplica inicial")
            original = next(iter(one))
            wait_for(lambda: {p["metadata"]["name"] for p in workloads()} == {original}, 90,
                     "la terminación de las otras réplicas iniciales")
            wait_for(lambda: criteria(lambda s: s["start"] >= baseline and s["same_game"]), 80, "los dos gateways")
            start = monotonic()
            scale(2)
            new, result["alta"] = observe_addition(kube, endpoints, gateway, original, start)
            scale_out_start = start
            sleep(4)
            # Favorece la retirada de la réplica inicial. Se comprueba la selección efectiva.
            old_cost = get("pod", original)["metadata"].get("annotations", {}).get(DELETE_COST)
            annotated = (original, old_cost)
            kube("annotate", f"pod/{original}", f"{DELETE_COST}=-2147483648", "--overwrite")
            if endpoints() != {original, new}:
                raise RuntimeError("La retirada requiere dos endpoints listos justo antes de reducir las réplicas")
            failure_start = monotonic()
            scale(1)
            failure_ack = monotonic()
            last_present = failure_start

            def removed():
                nonlocal last_present
                begin = monotonic()
                ready = endpoints()
                if len(ready) == 1 and ready <= {original, new}:
                    return next(iter(ready)), (last_present, monotonic())
                if ready == {original, new}:
                    last_present = begin
                return None

            survivor, retired = wait_for(removed, 40, "la retirada del endpoint detenido")
            result["baja"] = latency((failure_start, failure_ack), retired)
            result["superviviente"] = survivor
            wait_for(lambda: {p["metadata"]["name"] for p in workloads()} == {survivor}, 90,
                     "la terminación de la réplica retirada")
            only_survivor = monotonic()
            wait_for(lambda: criteria(lambda s: s["start"] >= only_survivor and s["same_game"]), 35,
                     "el acceso por ambos gateways con un solo endpoint")
            result["primer_200_solo_superviviente_s"] = {
                side: successful(rows[:], only_survivor, monotonic())[0]["end"] - failure_start
                for side, rows in traffic.items()
            }
            result["alta_atendio_en_solitario"] = survivor == new

            start = monotonic()
            scale(2)
            replacement, result["reincorporacion"] = observe_addition(kube, endpoints, gateway, survivor, start)
            if replacement in (original, new):
                raise RuntimeError("El endpoint reincorporado no pertenece a un Pod sustituto")
            result["sustituto"] = replacement

            scale(0)
            wait_for(lambda: not endpoints(), 80, "la retirada de todos los endpoints")
            empty = monotonic()
            wait_for(lambda: criteria(lambda s: s["start"] >= empty and s["status"] == 503
                                      and s["code"] == "SERVICES_UNAVAILABLE"), 80, "el 503 de ambos gateways")
            result["sin_endpoints_503"] = True
        finally:
            try:
                if annotated is not None:
                    name, previous_cost = annotated
                    if any(p["metadata"]["name"] == name for p in workloads()):
                        cost = f"{DELETE_COST}={previous_cost}" if previous_cost is not None else f"{DELETE_COST}-"
                        kube("annotate", f"pod/{name}", cost, "--overwrite")
            finally:
                try:
                    scale(prior)
                    restored = wait_for(lambda: ready if len(ready := endpoints()) == prior else None,
                                        270, "la restauración de las tres réplicas")
                    result["restaurado"] = sorted(restored)
                    if result.get("sin_endpoints_503"):
                        recovered = monotonic()
                        wait_for(lambda: criteria(lambda s: s["start"] >= recovered and s["same_game"]), 35,
                                 "el acceso por los dos gateways después de restaurar")
                        result["acceso_restaurado"] = True
                finally:
                    stop.set()
        web.result()
        mobile.result()
    if get("service", LOGIC)["spec"]["clusterIP"] != dns:
        raise RuntimeError("La dirección del Service cambió durante el ensayo")
    result["alta_http"] = {}
    for side, rows in traffic.items():
        during = [row for row in rows if scale_out_start <= row["start"] < failure_start]
        result["alta_http"][side] = {"muestras": len(during), "fallos": sum(not row["same_game"] for row in during)}
    return (all(result[key]["criterio"] == "cumple" for key in ("alta", "baja"))
            and all(summary["muestras"] > 0 and summary["fallos"] == 0 for summary in result["alta_http"].values())
            and result["alta_atendio_en_solitario"]
            and result["acceso_restaurado"])


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--execute", action="store_true")
    cli.add_argument("--test-context")
    cli.add_argument("--origin")
    cli.add_argument("--session", type=Path)
    args = cli.parse_args()
    if not args.execute:
        print("Plan: 3 → 1 → 2 → 1 → 2 → 0 → 3 réplicas, midiendo la publicación y la retirada de endpoints.")
        return 0
    if not (args.test_context and args.session and ORIGIN.fullmatch(args.origin or "")):
        cli.error("Indique el contexto de laboratorio, origen HTTPS y sesión privada")
    session = args.session.resolve()
    if session.is_relative_to(ROOT) or stat.S_IMODE(session.stat().st_mode) != 0o600:
        cli.error("La sesión debe estar fuera del repositorio y tener permisos 0600")
    token = json.loads(session.read_text(encoding="utf-8"))["token"]
    if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
        cli.error("Formato de sesión inválido")
    base = ROOT / "out/discovery"
    base.mkdir(parents=True, exist_ok=True)
    evidence = Path(tempfile.mkdtemp(prefix="run-", dir=base)) / "resultado.json"
    result = {"utc": datetime.now(timezone.utc).isoformat(), "endpoints": [], "http": {"web": [], "movil": []}}
    print(evidence, flush=True)

    def interrupted(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        return 0 if run(args.test_context, args.origin, token, result) else 1
    except (RuntimeError, subprocess.SubprocessError, OSError, HTTPException, KeyboardInterrupt) as error:
        print(f"Ensayo interrumpido: {type(error).__name__}")
        if type(error) is RuntimeError:
            print(error)
        return 1
    finally:
        evidence.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
