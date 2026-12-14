#!/usr/bin/env python3
"""Run the throttling comparison on a designated Kubernetes lab, or print its plan offline."""

import argparse
from base64 import urlsafe_b64decode
from collections import Counter
from datetime import datetime, timezone
from http.client import HTTPSConnection
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from uuid import UUID


ROOT = Path(__file__).resolve().parents[2]
NAMESPACE = "insightfulgames"
LOGIC = "game-logic-component"
WEB = "api-gateway-component"
MOBILE = "api-gateway-mobile"
ENABLE = "GAME_LOGIC_THROTTLING_ENABLED"
PREFIX = "GAME_LOGIC_THROTTLING_"
SELECTOR = f"app.kubernetes.io/name in ({LOGIC},{WEB},{MOBILE})"
ORIGIN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def read_sessions(paths, creation_rate):
    tokens = {}
    for name in paths:
        path = name.resolve()
        if path.is_relative_to(ROOT) or stat.S_IMODE(path.stat().st_mode) != 0o600:
            raise SystemExit("Use private session files outside the repository with mode 0600")
        token = json.loads(path.read_text(encoding="utf-8"))["token"]
        if not isinstance(token, str) or not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
            raise SystemExit("Invalid benchmark session")
        claims = token.split(".")[1]
        try:
            subject = UUID(str(json.loads(urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["sub"]))
        except (ValueError, KeyError, TypeError) as error:
            raise SystemExit("Invalid benchmark subject") from error
        if subject in tokens:
            raise SystemExit("Use a separate test account for each session")
        tokens[subject] = token
    # Reparte la carga entre cuentas de prueba. Una cuenta ofrece como máximo cuatro creaciones por minuto.
    required = (creation_rate + 3) // 4
    if len(tokens) < required:
        raise SystemExit(f"The offered creation rate requires at least {required} distinct test accounts")
    return list(tokens.values())


def seed_games(origin, tokens, count):
    # Cada solicitud medida mueve sobre una partida distinta en su versión inicial.
    endpoint = urlsplit(origin)
    connection = HTTPSConnection(endpoint.hostname, 30444, timeout=15)
    games = []
    interval = 60 / (4 * len(tokens))
    try:
        for i in range(count):
            started = time.monotonic()
            owner = i % len(tokens)
            connection.request("POST", "/games",
                               body='{"mode":"local","visibility":"private","timeControl":null}',
                               headers={"Authorization": f"Bearer {tokens[owner]}", "Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 201:
                raise SystemExit(f"Movement fixture creation failed with HTTP {response.status}")
            state = json.load(response)
            if (state.get("version"), state.get("status"), state.get("timeControl")) != (0, "in_progress", None):
                raise SystemExit("Movement fixtures must be active untimed games at version 0")
            games.append({"id": str(UUID(state["gameId"])), "owner": owner})
            time.sleep(max(0, interval - (time.monotonic() - started)))
    finally:
        connection.close()
    if len({game["id"] for game in games}) != count:
        raise SystemExit("Movement fixture returned duplicate games")
    return games


def snapshot(kube):
    pods = json.loads(kube("get", "pods", "-l", SELECTOR, "-o", "json"))["items"]
    inventory = {name: [] for name in (LOGIC, WEB, MOBILE)}
    for pod in pods:
        meta, status = pod["metadata"], pod["status"]
        if "deletionTimestamp" in meta:
            continue
        ready = any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))
        entry = {
            "name": meta["name"], "node": pod["spec"].get("nodeName"), "ready": ready,
            "containers": [{key: c[key] for key in ("name", "imageID", "restartCount")}
                           for c in status.get("containerStatuses", [])],
        }
        inventory[meta["labels"]["app.kubernetes.io/name"]].append(entry)
    return {name: sorted(entries, key=lambda pod: pod["name"]) for name, entries in inventory.items()}


def ready(inventory):
    return all(len(inventory[name]) == count and all(pod["ready"] for pod in inventory[name])
               for name, count in ((LOGIC, 3), (WEB, 3), (MOBILE, 1)))


def placement(inventory):
    return Counter(pod["node"] for pod in inventory[LOGIC])


def trial(args, run, kube_prefix, directory, fixture, settings, sessions):
    name, mode, rate, duration = run
    paths = {suffix: directory / f"{name}.{suffix}" for suffix in ("samples.ndjson", "summary.json", "monitor.jsonl", "log")}
    env = {k: v for k, v in os.environ.items() if not k.startswith("K6_") and not k.lower().endswith("_proxy")}
    env.update(P4_ORIGIN=args.origin, P4_WORKLOAD=name.rsplit("-", 2)[0], P4_SESSION=str(sessions),
               P4_GAMES=str(fixture), P4_RATE=str(rate), P4_DURATION=str(duration),
               P4_SUMMARY=str(paths["summary.json"]))
    command = ["k6", "run", "--config", str(settings), "--no-usage-report", "--include-system-env-vars",
               "--out", f"json={paths['samples.ndjson']}", str(ROOT / "performance/k6/throttling.js")]
    print(f"{name} {mode} {rate}/min {duration}s", flush=True)
    with paths["log"].open("w", encoding="utf-8") as log, paths["monitor.jsonl"].open("w", encoding="utf-8") as monitor:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=ROOT)
        try:
            while process.poll() is None:
                observation = {"utc": timestamp()}
                for key, cmd in (
                    ("resources", [*kube_prefix, "--request-timeout=4s", "top", "pods", "-l", SELECTOR, "--containers"]),
                    ("ping", ["ping", "-n", "-c", "1", "-W", "7", str(args.peer_ip)]),
                ):
                    sample = subprocess.run(cmd, capture_output=True, text=True, check=False)
                    observation[key] = {"exit": sample.returncode, "result": sample.stdout or sample.stderr}
                monitor.write(json.dumps(observation) + "\n")
                monitor.flush()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    return process.returncode


def execute(args, plan):
    prefix = ["kubectl", "--context", args.test_context, "--namespace", NAMESPACE]

    def kube(*cmd):
        return subprocess.run([*prefix, *cmd], check=True, capture_output=True, text=True, timeout=285).stdout

    namespace = json.loads(kube("get", "namespace", NAMESPACE, "-o", "json"))
    if namespace["metadata"].get("labels", {}).get("testing.insightfulgames/throttling") != "true":
        raise SystemExit("Use a dedicated test cluster with the throttling benchmark namespace label")
    access = json.loads(kube("get", "configmap", "insightfulgames-acceso", "-o", "json"))["data"]
    if args.origin not in access["WS_ALLOWED_ORIGINS"].split(","):
        raise SystemExit("The HTTPS origin does not match the designated test cluster")
    deployment = json.loads(kube("get", "deployment", LOGIC, "-o", "json"))
    pod = deployment["spec"]["template"]["spec"]
    container = next(c for c in pod["containers"] if c["name"] == "game-logic")
    init = next(c for c in pod["initContainers"] if c["name"] == "esperar-mongo")
    if container["image"] != args.image or init["image"] != args.image:
        raise SystemExit("Game Logic and its init container must use the expected immutable test image")
    override = next((item for item in container.get("env", []) if item["name"] == ENABLE), None)
    if override is not None and override.get("value") not in ("true", "false"):
        raise SystemExit("The existing throttling override cannot be restored as a literal value")
    previous = override["value"] if override else None
    config = json.loads(kube("get", "configmap", "game-logic-config", "-o", "json"))["data"]
    quotas = {key: config[PREFIX + key] for key in ("CREATION_LIMIT", "CREATION_PERIOD_SECONDS",
                                                   "MOVEMENT_LIMIT", "MOVEMENT_PERIOD_SECONDS")}
    if any(item["name"] in {PREFIX + key for key in quotas} for item in container.get("env", [])):
        raise SystemExit("Use the Game Logic ConfigMap for all test thresholds")
    cooldown = max(65, max(int(quotas[key]) for key in quotas if key.endswith("PERIOD_SECONDS")) + 5)
    initial = snapshot(kube)
    if not ready(initial):
        raise SystemExit("The lab must begin with three Ready Game Logic Pods, three web gateways and one mobile gateway")
    kube("top", "pods", "-l", SELECTOR, "--containers")
    tokens = read_sessions(args.session, args.creation_rate)
    output = ROOT / "out/throttling"
    output.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="run-", dir=output))
    write_json(directory / "plan.json", {"start": timestamp(), "runs": plan, "quotas": quotas,
                                         "image": args.image, "original_override": previous, "initial": initial,
                                         "accounts": len(tokens)})
    print(f"Evidence: {directory}", flush=True)

    def mode(value):
        kube("set", "env", f"deployment/{LOGIC}", "--containers=game-logic",
             f"{ENABLE}={value}" if value is not None else f"{ENABLE}-")
        kube("rollout", "status", f"deployment/{LOGIC}", "--timeout=270s")

    statuses = []
    with tempfile.TemporaryDirectory(prefix="ig-throttling-") as private:
        settings = Path(private) / "k6.json"
        write_json(settings, {})
        sessions = Path(private) / "sessions.json"
        write_json(sessions, tokens)
        fixture = Path(private) / "games.json"
        try:
            for run in plan:
                name, value, rate, duration = run
                if name == "movement-1-false":
                    mode("false")
                    time.sleep(cooldown)
                    total = sum(r * d // 60 for n, _, r, d in plan if n.startswith("movement-"))
                    games = iter(seed_games(args.origin, tokens, total))
                mode(value)
                time.sleep(cooldown)
                before = snapshot(kube)
                if not ready(before):
                    raise SystemExit("Lab replica counts changed or a Pod is not Ready")
                if name.startswith("movement-"):
                    write_json(fixture, [next(games) for _ in range(rate * duration // 60)])
                started = timestamp()
                status = trial(args, run, prefix, directory, fixture, settings, sessions)
                after = snapshot(kube)
                comparable = (before == after and placement(before) == placement(initial)
                              and all(before[n] == initial[n] for n in (WEB, MOBILE)))
                record = {"run": name, "start": started, "end": timestamp(), "k6_exit": status,
                          "comparable_pods": comparable,
                          "before": before, "after": after}
                statuses.append(record)
                write_json(directory / "runs.json", statuses)
                # 99 es el código de k6 cuando se incumple un umbral. Se conserva la comparación.
                if status not in (0, 99) or not ready(after):
                    raise SystemExit("Trial execution failed or readiness was lost; inspect the retained evidence")
        finally:
            mode(previous)
            restored = snapshot(kube)
            write_json(directory / "restored.json", {"at": timestamp(), "original_override": previous, "pods": restored})
            if not ready(restored):
                raise SystemExit("Original setting restored, but expected readiness was not recovered")
    return 1 if any(row["k6_exit"] != 0 or not row["comparable_pods"] for row in statuses) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Allow changes and HTTP traffic in the designated test lab")
    parser.add_argument("--test-context")
    parser.add_argument("--origin")
    parser.add_argument("--peer-ip", type=IPv4Address)
    parser.add_argument("--session", type=Path, action="append", help="Repeat for each distinct private test account")
    parser.add_argument("--image", help="Immutable Game Logic image reference")
    for workload, rate, duration in (("creation", 120, 90), ("movement", 240, 60)):
        parser.add_argument(f"--{workload}-rate", type=int, default=rate, help="Offered requests per minute")
        parser.add_argument(f"--{workload}-duration", type=int, default=duration, help="Seconds per trial")
    args = parser.parse_args()
    workloads = (("creation", args.creation_rate, args.creation_duration),
                 ("movement", args.movement_rate, args.movement_duration))
    for _, rate, duration in workloads:
        if rate <= 0 or duration <= 0 or rate * duration % 60:
            parser.error("Each rate and duration must give a positive whole number of offered requests")
    plan = [(f"{workload}-{i}-{mode}", mode, rate, duration)
            for workload, rate, duration in workloads
            for i, mode in enumerate(("false", "true", "true", "false"), start=1)]
    if not args.execute:
        print(json.dumps(plan, indent=2))
        return 0
    if not (args.test_context and args.session and ORIGIN.fullmatch(args.origin or "")
            and args.peer_ip is not None and args.peer_ip in IPv4Network("100.64.0.0/10")
            and re.fullmatch(r"[^\s]+@sha256:[0-9a-f]{64}", args.image or "")):
        parser.error("Execution requires explicit test context, HTTPS origin, tailnet peer, private session and image digest")
    # SIGTERM sigue el mismo contexto de restauración que Ctrl-C.
    def interrupted(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        return execute(args, plan)
    except subprocess.CalledProcessError as failure:
        parser.exit(1, f"Command failed ({failure.returncode}): {failure.stderr or 'check the local evidence'}\n")
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
