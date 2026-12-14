"""Run controlled comparisons through the existing web WAF and reverse proxy."""

import argparse
import base64
import contextlib
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

from session import ORIGIN, ROOT
from summarize import summarize_trial


GATEWAY = "api-gateway-component"
SELECTOR = f"app.kubernetes.io/name={GATEWAY}"
POD_LOG = re.compile(r'(?P<time>\S+).*?"(?:(?P<http>GET)|(?P<ws>WebSocket)) '
                     r'(?P<target>[^ "]+)(?: HTTP/[\d.]+)?" (?P<status>\d{3}|\[accepted\]|\[rejected\])')
ROUTES = {"/games", "/profile/me", "/stats/me"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def save(path, document):
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


class Cluster:
    def __init__(self, context, namespace):
        self.namespace = namespace
        self.command = ["kubectl", "--context", context, "-n", namespace, "--request-timeout=10s"]

    def call(self, *args):
        result = subprocess.run([*self.command, *args], capture_output=True, text=True, timeout=15)
        if result.returncode:
            raise RuntimeError(f"kubectl {args[0]} failed (exit {result.returncode}): {result.stderr.strip()}")
        return result.stdout

    def get(self, *args):
        return json.loads(self.call("get", *args, "-o", "json"))

    def scale(self, replicas):
        self.call("scale", f"deployment/{GATEWAY}", f"--replicas={replicas}")

    def endpoints(self):
        endpoints = self.get("endpointslices", "-l", f"kubernetes.io/service-name={GATEWAY}")["items"]
        return sorted({e["targetRef"]["name"] for s in endpoints for e in s["endpoints"]
                       if e.get("targetRef") and e.get("conditions", {}).get("ready") is True})

    def snapshot(self):
        deployment = self.get("deployment", GATEWAY)
        pods = self.get("pods", "-l", SELECTOR)["items"]
        return {
            "desired": deployment["spec"]["replicas"],
            "available": deployment["status"].get("availableReplicas", 0),
            "generation": deployment["metadata"]["generation"],
            "observed": deployment["status"].get("observedGeneration"),
            "pods": {
                p["metadata"]["name"]: {
                    "uid": p["metadata"]["uid"], "node": p["spec"].get("nodeName"),
                    "ready": any(c["type"] == "Ready" and c["status"] == "True"
                                 for c in p["status"].get("conditions", [])),
                    "terminating": bool(p["metadata"].get("deletionTimestamp")),
                    "restarts": {c["name"]: c["restartCount"] for c in p["status"].get("containerStatuses", [])},
                    "images": {c["name"]: c.get("imageID") for c in p["status"].get("containerStatuses", [])},
                } for p in pods
            },
            "endpoints": self.endpoints(),
        }

    def wait_ready(self, replicas):
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            state = self.snapshot()
            pods = state["pods"]
            if (state["desired"] == state["available"] == replicas == len(pods)
                    and state["generation"] == state["observed"]
                    and set(state["endpoints"]) == set(pods)
                    and all(p["ready"] and not p["terminating"] for p in pods.values())):
                return state
            time.sleep(3)
        raise RuntimeError(f"Gateway did not settle at {replicas} replicas and ready endpoints")

    def metrics(self):
        paths = {
            "pods": f"/apis/metrics.k8s.io/v1beta1/namespaces/{self.namespace}/pods",
            "nodes": "/apis/metrics.k8s.io/v1beta1/nodes",
        }
        return {name: json.loads(self.call("get", "--raw", path)) for name, path in paths.items()}


def collect_resources(cluster, output, stop):
    with output.open("w", encoding="utf-8", buffering=1) as stream:
        while not stop.is_set():
            sample = {"observed_at": now()}
            try:
                sample.update(cluster.metrics())
                sample["gateway_endpoints"] = cluster.endpoints()
            except (RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
                sample["collection_error"] = type(exc).__name__
            stream.write(json.dumps(sample) + "\n")
            stop.wait(5)


def tagged_event(line, run):
    found = POD_LOG.search(line)
    if not found:
        return None
    url = urlsplit(found["target"])
    query = parse_qs(url.query)
    sample = query.get("lb_sample", [""])[0]
    if query.get("lb_run") != [run] or not sample.isdecimal():
        return None
    if found["http"] and url.path in ROUTES:
        route = url.path
        protocol = "http"
    elif found["ws"] and re.fullmatch(r"/ws/games/[0-9a-f-]{36}", url.path, re.I):
        route = "/ws/games/{id}"
        protocol = "wss"
    else:
        return None
    return {"timestamp": found["time"], "sample": int(sample), "route": route,
            "protocol": protocol, "status": found["status"].strip("[]")}


def collect_distribution(cluster, path, run, since, pods):
    failures = []
    with path.open("w", encoding="utf-8") as stream:
        for pod in pods:
            try:
                logs = cluster.call("logs", pod, "--timestamps=true", f"--since-time={since}")
            except (RuntimeError, subprocess.TimeoutExpired):
                failures.append(pod)
                continue
            for line in logs.splitlines():
                event = tagged_event(line, run)
                if event:
                    stream.write(json.dumps({"pod": pod, **event}) + "\n")
    return failures


def fixture_check(path, seconds_needed, *, require_game):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        raise ValueError("The session fixture must be a regular file with mode 0600")
    if path.is_relative_to(ROOT):
        raise ValueError("Keep the session fixture outside the repository")
    fixture = json.loads(path.read_text())
    token = fixture["token"]
    if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
        raise ValueError("Invalid session fixture token format")
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if claims["exp"] - time.time() < seconds_needed:
        raise ValueError("The benchmark session expires too soon. Renew it before running the suite")
    if require_game:
        game_id = fixture.get("gameId")
        if not isinstance(game_id, str) or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", game_id, re.I | re.ASCII
        ):
            raise ValueError("WSS requires a fixture created with session.py --game-id; use --http-only for a token-only fixture")


def execute_trial(cluster, args, scope, trial, probe_command):
    mode, rate, replicas = trial
    count = len(list(scope.glob("trial-*"))) + 1
    path = scope / f"trial-{count:02d}-{mode}-{rate}rps-{replicas}pods"
    path.mkdir(mode=0o700)
    marker = f"{scope.name}-{count:02d}"
    duration = args.ws_seconds if mode == "wss" else args.seconds
    start_state = cluster.wait_ready(replicas)
    save(path / "before.json", start_state)
    started = now()
    metadata = {"marker": marker, "mode": mode, "rate_per_second": rate,
                "replicas": replicas, "seconds": duration, "start": started}
    save(path / "trial.json", metadata)

    env = {k: v for k, v in os.environ.items()
           if not k.startswith("K6_") and k.lower() not in {"http_proxy", "https_proxy", "all_proxy"}}
    env.update(WEB_URL=args.origin, LB_MODE=mode, LB_RUN=marker, LB_RATE=str(rate),
               LB_SECONDS=str(duration), LB_SESSION_FILE=str(args.session),
               LB_SUMMARY=str(path / "k6-summary.json"))
    stop = threading.Event()
    sampler = threading.Thread(target=collect_resources, args=(cluster, path / "resources.ndjson", stop))
    sampler.start()
    try:
        probe_timeout = duration + 40
        ping = [*probe_command, "env", "LC_ALL=C", "ping", "-4", "-n", "-D", "-O",
                "-i", "1", "-W", "8", "-w", str(probe_timeout), args.peer_ip]
        with (path / "network-pc-a-to-pc-b.log").open("w") as network, (path / "k6-console.log").open("w") as console:
            probe = subprocess.Popen(ping, stdout=network, stderr=subprocess.STDOUT)
            try:
                result = subprocess.run(
                    ["k6", "run", "--quiet", "--no-usage-report", "--include-system-env-vars",
                     "--config", str(scope / "k6-config.json"), "--out", f"json={path / 'k6.json.gz'}",
                     str(ROOT / "performance/k6/load-balancer.js")],
                    env=env, stdout=console, stderr=subprocess.STDOUT,
                    timeout=duration + 65,
                )
                metadata["k6_exit"] = result.returncode
                metadata["end"] = now()
                stop.set()
                metadata["network_exit"] = probe.wait(timeout=probe_timeout + 10)
            finally:
                if probe.poll() is None:
                    probe.terminate()
                    probe.wait(timeout=5)
    finally:
        stop.set()
        sampler.join()
        save(path / "trial.json", metadata)

    end_state = cluster.snapshot()
    save(path / "after.json", end_state)
    metadata.update(topology_stable=start_state == end_state,
                    log_failures=collect_distribution(cluster, path / "gateway-events.ndjson",
                                                      marker, started, start_state["pods"]))
    save(path / "trial.json", metadata)
    summary = summarize_trial(path, metadata, start_state["pods"])
    save(path / "summary.json", summary)
    print(f"{path.name}: {summary['successful_per_second']:.2f} successful/s, "
          f"link={summary['network']['classification']}, usable={summary['valid_measurement']}", flush=True)
    if metadata["k6_exit"] != 0:
        raise RuntimeError("k6 failed; trial evidence was retained")
    if summary["successful"] and not summary["distribution"]["unique_samples"]:
        raise RuntimeError("Successful traffic was not identifiable in gateway logs; check access logging and markers")
    return {"trial": path.name, "mode": mode, "rate": rate, "replicas": replicas, **summary}


def comparison(samples):
    pairs = []
    for first, second in zip(samples[::2], samples[1::2]):
        one, three = sorted((first, second), key=lambda row: row["replicas"])
        pairs.append({
            "mode": one["mode"], "rate_per_second": one["rate"], "order": [first["replicas"], second["replicas"]],
            "one_pod_trial": one["trial"], "three_pod_trial": three["trial"],
            "valid_measurement": one["valid_measurement"] and three["valid_measurement"],
            "stable_link_comparison": one["stable_link_comparison"] and three["stable_link_comparison"],
            "successful_per_second_delta": three["successful_per_second"] - one["successful_per_second"],
            "one_pod": {k: one[k] for k in ("successful_per_second", "http_wall_ms", "websocket_open_ms",
                                           "failure_outcomes", "network")},
            "three_pods": {k: three[k] for k in ("successful_per_second", "http_wall_ms", "websocket_open_ms",
                                                "failure_outcomes", "network")},
        })
    return pairs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", help="Kubernetes context used for scaling and observations")
    parser.add_argument("--namespace", default="insightfulgames")
    parser.add_argument("--origin", help="Public HTTPS MagicDNS web origin")
    parser.add_argument("--session", type=Path, help="Private fixture path outside the repo")
    parser.add_argument("--probe-host", help="SSH destination on PC-A, or local when running on PC-A")
    parser.add_argument("--rates", nargs="+", type=int, default=[10, 30])
    parser.add_argument("--fresh-rate", default=10, type=int)
    parser.add_argument("--http-only", action="store_true", help="Run the HTTP reuse and fresh-connection treatments")
    parser.add_argument("--ws-rate", default=1, type=int)
    parser.add_argument("--seconds", default=90, type=int)
    parser.add_argument("--ws-seconds", default=45, type=int)
    parser.add_argument("--cooldown", default=15, type=int)
    parser.add_argument("--execute", action="store_true", help="Run the test and temporarily change the scale")
    args = parser.parse_args()
    positive = [*args.rates, args.fresh_rate, args.seconds]
    if not args.http_only:
        positive.extend([args.ws_rate, args.ws_seconds])
    if min(positive) < 1 or args.cooldown < 0:
        parser.error("Rates and durations must be positive and cooldown must be non-negative")
    treatments = [("reuse", rate) for rate in args.rates] + [("fresh", args.fresh_rate)]
    wss_seconds = None if args.http_only else args.ws_seconds
    if not args.http_only:
        treatments.append(("wss", args.ws_rate))
    plan = [(mode, rate, replicas) for mode, rate in treatments for replicas in (1, 3, 3, 1)]
    if not args.execute:
        print(json.dumps({"mode_rate_replicas": plan, "http_only": args.http_only, "http_seconds": args.seconds,
                          "wss_seconds": wss_seconds, "cooldown_seconds": args.cooldown}, indent=2))
        return

    if not all((args.context, args.origin, args.session, args.probe_host)) or not ORIGIN.fullmatch(args.origin):
        parser.error("--execute requires --context, the cluster --origin, --session and --probe-host")
    if any(shutil.which(name) is None for name in ("kubectl", "k6")):
        parser.error("kubectl and k6 are required")
    args.session = args.session.resolve()
    required_seconds = sum((args.ws_seconds if m == "wss" else args.seconds) + args.cooldown + 70
                           for m, _, _ in plan)
    fixture_check(args.session, required_seconds, require_game=not args.http_only)
    cluster = Cluster(args.context, args.namespace)
    config = cluster.get("configmap", "insightfulgames-acceso")
    if args.origin not in config["data"]["WS_ALLOWED_ORIGINS"].split(","):
        raise ValueError("Origin does not match the deployed WebSocket allowlist")
    node_ips = {name: next(a["address"] for a in cluster.get("node", name)["status"]["addresses"]
                          if a["type"] == "InternalIP") for name in ("pc-a", "pc-b")}
    if any(ipaddress.ip_address(ip) not in ipaddress.ip_network("100.64.0.0/10") for ip in node_ips.values()):
        raise ValueError("Expected Tailscale IPv4 addresses on both K3s nodes")
    args.peer_ip = node_ips["pc-b"]
    probe_command = [] if args.probe_host == "local" else [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "--", args.probe_host,
    ]
    probe_source = subprocess.check_output([*probe_command, "tailscale", "ip", "-4"], text=True, timeout=12)
    if node_ips["pc-a"] not in probe_source.split():
        raise ValueError("The network probe must originate on PC-A")
    subprocess.run([*probe_command, "ping", "-V"], check=True, capture_output=True, timeout=12)
    cluster.metrics()
    original = cluster.wait_ready(3)
    if any(h["spec"]["scaleTargetRef"]["name"] == GATEWAY for h in cluster.get("hpa")["items"]):
        raise ValueError("The gateway replica count is managed by an HPA")

    os.umask(0o077)
    evidence = ROOT / "evidence/load-balancer/runs"
    evidence.mkdir(parents=True, exist_ok=True)
    scope = Path(tempfile.mkdtemp(prefix=datetime.now(timezone.utc).strftime("lb-%Y%m%d-%H%M%S-"), dir=evidence))
    # mkdtemp may add underscores, which are fine in the path but not in a request marker.
    if not re.fullmatch("[a-z0-9-]+", scope.name):
        scope = scope.rename(scope.with_name(scope.name.replace("_", "-")))
    save(scope / "k6-config.json", {})
    save(scope / "experiment.json", {"origin": args.origin, "context": args.context,
         "initial": original, "plan": plan, "http_only": args.http_only, "http_seconds": args.seconds,
         "wss_seconds": wss_seconds,
         "cooldown_seconds": args.cooldown, "node_ips": node_ips,
         "k6_version": subprocess.check_output(["k6", "version"], text=True).strip()})
    print(f"Evidence directory: {scope.relative_to(ROOT)}", flush=True)

    def interrupt(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    samples = []
    try:
        for trial in plan:
            duration = args.ws_seconds if trial[0] == "wss" else args.seconds
            fixture_check(args.session, duration + 40, require_game=not args.http_only)
            replicas = trial[2]
            if cluster.snapshot()["desired"] != replicas:
                cluster.scale(replicas)
            cluster.wait_ready(replicas)
            time.sleep(args.cooldown)
            samples.append(execute_trial(cluster, args, scope, trial, probe_command))
            save(scope / "comparison.json", comparison(samples))
    finally:
        for attempt in range(3):
            try:
                cluster.scale(3)
                save(scope / "restored.json", cluster.wait_ready(3))
                print("Restored three ready gateway replicas", flush=True)
                break
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                save(scope / "restore-error.json", {"attempt": attempt + 1, "error": str(exc)})
                if attempt == 2:
                    raise
                time.sleep(3)


if __name__ == "__main__":
    main()
