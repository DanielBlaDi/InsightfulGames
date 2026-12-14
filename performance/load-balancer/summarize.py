"""Summarize a trial from its preserved k6, gateway, network, and Metrics API samples."""

from collections import Counter, defaultdict
import gzip
import json
import re
from statistics import mean


def documents(path, opener=open):
    if path.exists():
        with opener(path, "rt", encoding="utf-8") as stream:
            for line in stream:
                yield json.loads(line)


def trend(summary, name):
    values = summary.get("metrics", {}).get(name, {}).get("values", {})
    return {stat: values.get(key) for stat, key in (("p50", "med"), ("p95", "p(95)"), ("p99", "p(99)"))}


def summarize_network(path, minimum_samples):
    log = path.read_text()
    counts = re.search(r"(\d+) packets transmitted, (\d+)(?: packets)? received.*?([\d.]+)% packet loss", log)
    delays = re.search(r"= ([\d.]+)/([\d.]+)/([\d.]+)/([\d.]+) ms", log)
    if not counts:
        return {"classification": "unknown"}
    sent, received, loss = int(counts[1]), int(counts[2]), float(counts[3])
    max_rtt = float(delays[3]) if delays else None
    classification = "unstable" if loss > 2 or (max_rtt is not None and max_rtt >= 6000) else "stable"
    if sent < minimum_samples or (max_rtt is None and received > 0):
        classification = "unknown"
    return {
        "classification": classification, "sent": sent, "received": received, "loss_pct": loss,
        "avg_rtt_ms": float(delays[2]) if delays else None, "max_rtt_ms": max_rtt,
    }


def quantity(value):
    match = re.fullmatch(r"([\d.]+)(n|u|m|Ki|Mi|Gi|Ti|k|M|G)?", value)
    if not match:
        raise ValueError(f"Unsupported Kubernetes resource quantity: {value}")
    units = {None: 1, "n": 1e-9, "u": 1e-6, "m": 1e-3, "Ki": 1024, "Mi": 1024**2,
             "Gi": 1024**3, "Ti": 1024**4, "k": 1000, "M": 1000**2, "G": 1000**3}
    return float(match[1]) * units[match[2]]


def summarize_resources(path, gateway_pods):
    buckets = defaultdict(list)
    seen = set()
    failures = 0
    changed_endpoints = 0
    for sample in documents(path):
        if sample.get("collection_error"):
            failures += 1
            continue
        if set(sample["gateway_endpoints"]) != set(gateway_pods):
            changed_endpoints += 1
        gateway = {}
        for kind in ("pods", "nodes"):
            for item in sample[kind]["items"]:
                name = item["metadata"]["name"]
                signature = (kind, name, item["timestamp"])
                usage = [c["usage"] for c in item["containers"]] if kind == "pods" else [item["usage"]]
                cpu = sum(quantity(part["cpu"]) for part in usage)
                memory = sum(quantity(part["memory"]) for part in usage) / 1024**2
                if name in gateway_pods and kind == "pods":
                    gateway[name] = (cpu, memory, item["timestamp"])
                if signature not in seen:
                    seen.add(signature)
                    buckets[f"{kind}/{name}"].append((cpu, memory))
        if set(gateway) == set(gateway_pods):
            signature = tuple(sorted((name, values[2]) for name, values in gateway.items()))
            if signature not in seen:
                seen.add(signature)
                buckets["gateway_total"].append((sum(v[0] for v in gateway.values()),
                                                  sum(v[1] for v in gateway.values())))
    return {
        "samples_failed": failures,
        "samples_with_different_gateway_endpoints": changed_endpoints,
        "usage": {
            key: {"samples": len(values), "mean_cpu_cores": mean(v[0] for v in values),
                  "peak_cpu_cores": max(v[0] for v in values), "mean_memory_mib": mean(v[1] for v in values),
                  "peak_memory_mib": max(v[1] for v in values)}
            for key, values in buckets.items()
        },
    }


def summarize_trial(path, metadata, pods):
    offered = metadata["seconds"] * metadata["rate_per_second"]
    counters = Counter()
    outcomes = Counter()
    statuses = Counter()
    protocols = Counter()
    for entry in documents(path / "k6.json.gz", gzip.open):
        if entry["type"] != "Point":
            continue
        name, data = entry["metric"], entry["data"]
        tags = data.get("tags", {})
        if name in {"lb_started", "lb_success", "dropped_iterations", "lb_ws_pongs",
                    "lb_client_tcp_connect", "http_reqs", "ws_sessions"}:
            counters[name] += data["value"]
        if name == "lb_failed" and data["value"]:
            outcomes[tags.get("outcome", "unknown")] += 1
        if name == "http_reqs":
            statuses[tags.get("status", "unknown")] += data["value"]
            protocols[tags.get("proto", "unknown")] += data["value"]
    by_pod = Counter(dict.fromkeys(pods, 0))
    gateway_status = Counter()
    ids = Counter()
    for event in documents(path / "gateway-events.ndjson"):
        gateway_status[event["status"]] += 1
        if event["protocol"] == "http" or event["status"] == "accepted":
            by_pod[event["pod"]] += 1
            ids[event["sample"]] += 1
    arrivals = sum(by_pod.values())
    summary_path = path / "k6-summary.json"
    k6 = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    resources = summarize_resources(path / "resources.ndjson", pods)
    network = summarize_network(path / "network-pc-a-to-pc-b.log", metadata["seconds"])
    topology_stable = metadata["topology_stable"] and not resources["samples_with_different_gateway_endpoints"]
    complete = (topology_stable and metadata["k6_exit"] == 0 and counters["dropped_iterations"] == 0
                and abs(counters["lb_started"] - offered) <= 1
                and (k6.get("metrics") is not None) and "gateway_total" in resources["usage"])
    return {
        "valid_measurement": complete,
        "stable_link_comparison": complete and network["classification"] == "stable",
        "offered": offered, "started": counters["lb_started"], "dropped": counters["dropped_iterations"],
        "http_completed": counters["http_reqs"], "http_completed_per_second": counters["http_reqs"] / metadata["seconds"],
        "http_responses": counters["http_reqs"] - statuses["0"],
        "successful": counters["lb_success"],
        "successful_per_second": counters["lb_success"] / metadata["seconds"],
        "failure_rate": sum(outcomes.values()) / counters["lb_started"] if counters["lb_started"] else None,
        "failure_outcomes": dict(outcomes), "http_statuses": dict(statuses), "client_protocols": dict(protocols),
        "http_transport_errors": statuses["0"],
        "http_4xx": sum(n for status, n in statuses.items() if re.fullmatch("4[0-9]{2}", status)),
        "http_5xx": sum(n for status, n in statuses.items() if re.fullmatch("5[0-9]{2}", status)),
        "client_new_tcp_samples": counters["lb_client_tcp_connect"],
        "http_wall_ms": trend(k6, "lb_http_wall_ms"), "http_request_ms": trend(k6, "http_req_duration"),
        "client_tls_handshake_ms": trend(k6, "http_req_tls_handshaking"),
        "websocket_open_ms": trend(k6, "lb_ws_open_ms"), "websocket_initial_state_ms": trend(k6, "lb_ws_initial_state_ms"),
        "websocket_pongs": counters["lb_ws_pongs"],
        "distribution": {
            "per_pod": {p: {"count": n, "share": n / arrivals if arrivals else None} for p, n in by_pod.items()},
            "gateway_statuses": dict(gateway_status), "unique_samples": len(ids),
            "duplicate_samples": sum(n > 1 for n in ids.values()),
            "started_without_matching_gateway_event": max(0, counters["lb_started"] - len(ids)),
            "log_failures": metadata["log_failures"],
            "attribution_valid": topology_stable and not metadata["log_failures"] and arrivals > 0,
        },
        "network": network, "resources": resources,
    }
