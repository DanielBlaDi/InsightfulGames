import httpx
import ssl
import os
import uuid
import json
import sys
import time
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ctx = ssl.create_default_context(
    cafile=os.environ["TLS_CA_FILE"]
)

results = []

def check(name, ok, detail):
    results.append({
        "test": name,
        "ok": bool(ok),
        "detail": detail
    })
    print(f"{'OK' if ok else 'FAIL'} - {name}: {detail}")

def logs(container, since):
    p = subprocess.run(
        ["docker", "logs", "--since", since, container],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True
    )
    return p.stdout + p.stderr

for channel, port, prefix in [
    ("web", 8443, "/api"),
    ("mobile", 8444, "")
]:
    print(f"\n=== WAF {channel.upper()} ===")

    since = datetime.now(timezone.utc).isoformat()
    probes = []

    with httpx.Client(
        base_url=f"https://localhost:{port}",
        verify=ctx,
        timeout=20,
        trust_env=False
    ) as client:

        cases = [
            ("SQLi query", "GET", "/stats/me",
             {"q": "1' OR '1'='1"}, None),

            ("SQLi JSON", "POST", "/auth/login",
             {}, {"username": "1' OR '1'='1",
                  "password": "test"}),

            ("XSS query", "GET", "/stats/me",
             {"q": "<script>alert(1)</script>"}, None),

            ("XSS JSON", "POST", "/auth/login",
             {}, {"username": "<script>alert(1)</script>",
                  "password": "test"}),

            ("PUT blocked", "PUT", "/games",
             {}, {"mode": "local"})
        ]

        for name, method, route, params, body in cases:
            marker = uuid.uuid4().hex
            params = {**params, "probe": marker}

            r = client.request(
                method,
                prefix + route,
                params=params,
                json=body
            )

            probes.append((name, marker, r.status_code))

        credentials = {
            "username": "waf_" + uuid.uuid4().hex[:10],
            "password": "Clave-Segura-123"
        }

        r = client.post(
            prefix + "/auth/register",
            json=credentials
        )
        check(channel + " legitimate register",
              r.status_code == 201, r.status_code)

        r = client.post(
            prefix + "/auth/login",
            json=credentials
        )
        check(channel + " legitimate login",
              r.status_code == 200, r.status_code)

        if r.status_code == 200:
            if channel == "mobile":
                client.headers["Authorization"] = (
                    "Bearer " + r.json()["accessToken"]
                )

            legitimate_marker = uuid.uuid4().hex

            r = client.get(
                prefix + "/stats/me",
                params={"probe": legitimate_marker}
            )
            check(channel + " legitimate stats",
                  r.status_code == 200, r.status_code)

            r = client.post(
                prefix + "/games",
                json={"mode": "local"}
            )
            check(channel + " legitimate game",
                  r.status_code == 201, r.status_code)
        else:
            legitimate_marker = None
            check(channel + " legitimate stats", False, "not run")
            check(channel + " legitimate game", False, "not run")

    time.sleep(1)

    edge_logs = logs(f"waf-{channel}", since)
    proxy_logs = logs(f"reverse-proxy-{channel}", since)

    logging_verified = bool(
        legitimate_marker and legitimate_marker in proxy_logs
    )

    check(channel + " proxy logging control",
          logging_verified, logging_verified)

    for name, marker, status in probes:
        detected = marker in edge_logs
        forwarded = marker in proxy_logs

        check(
            channel + " " + name,
            status == 403 and detected
            and not forwarded and logging_verified,
            {
                "status": status,
                "waf_logged": detected,
                "reached_proxy_log": forwarded
            }
        )

output = Path(sys.argv[1])
output.write_text(
    json.dumps(results, indent=2),
    encoding="utf-8"
)

passed = sum(r["ok"] for r in results)
print(f"\n{passed}/{len(results)} checks passed")
print(output)

raise SystemExit(0 if passed == len(results) else 1)
