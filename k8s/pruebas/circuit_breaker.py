"""Toma muestras HTTPS de Profile/Stats y Game Logic en cada fase del laboratorio."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit

from service_discovery import ORIGIN, ROOT, request


def collect(origin, token, phase, count):
    host = urlsplit(origin).hostname

    def entry(port, prefix, auth):
        observations = []
        started = monotonic()
        for _ in range(count):
            for path in ("/profile/me", "/games?limit=1"):
                before = monotonic()
                status, data = request(host, port, prefix + path, auth)
                error = data.get("error")
                observations.append({"path": path, "status": status, "start_s": before - started,
                                     "elapsed_s": monotonic() - before,
                                     "code": error.get("code") if isinstance(error, dict) else None})
                if phase == "recovery" and path == "/profile/me" and status == 200:
                    return observations
            sleep(0.5)
        return observations

    with ThreadPoolExecutor(max_workers=2) as workers:
        web = workers.submit(entry, 30443, "/api", {"Cookie": f"session={token}"})
        mobile = workers.submit(entry, 30444, "", {"Authorization": f"Bearer {token}"})
        return {"web": web.result(), "movil": mobile.result()}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--origin", required=True)
    cli.add_argument("--session", type=Path, required=True)
    cli.add_argument("--phase", choices=("baseline", "fault", "recovery"), required=True)
    cli.add_argument("--count", type=int, default=24)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    session = args.session.resolve()
    if (not ORIGIN.fullmatch(args.origin) or args.count < 1 or session.is_relative_to(ROOT)
            or session.stat().st_mode & 0o777 != 0o600):
        cli.error("Use el origen HTTPS del laboratorio, un número positivo y una sesión privada 0600")
    output = args.output.resolve()
    if output.exists() or not output.is_relative_to(ROOT / "out"):
        cli.error("Use un nuevo archivo bajo out/")
    started = datetime.now(timezone.utc).isoformat()
    samples = collect(args.origin, json.loads(session.read_text())["token"], args.phase, args.count)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as file:
        json.dump({"utc": started, "fase": args.phase, "muestras": samples}, file, indent=2)
    print(output)


if __name__ == "__main__":
    main()
