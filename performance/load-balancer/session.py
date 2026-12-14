"""Create a private web session fixture, with a game for optional WSS trials."""

import argparse
from getpass import getpass
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import UUID


ORIGIN = re.compile(r"https://[a-z0-9-]+\.[a-z0-9-]+\.ts\.net:30443")
ROOT = Path(__file__).resolve().parents[2]


def request(origin, method, path, headers, payload=None):
    endpoint = urlsplit(origin)
    connection = HTTPSConnection(endpoint.hostname, endpoint.port, timeout=15)
    try:
        connection.request(method, path, body=payload, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise SystemExit(f"Fixture request returned HTTP {response.status} for {method} {path.split('/')[2]}")
        return json.load(response)
    finally:
        connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--game-id", type=UUID, help="Active untimed local game for WSS trials")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not ORIGIN.fullmatch(args.origin) or args.output.exists() or args.output.resolve().is_relative_to(ROOT):
        parser.error("Use the cluster HTTPS origin and a new private output file outside the repository")

    username = input("Existing benchmark username: ")
    password = getpass("Benchmark password: ")
    response = request(args.origin, "POST", "/api/auth/login", {"Content-Type": "application/json"},
                       json.dumps({"username": username, "password": password}))
    token = response["accessToken"]
    if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token, re.ASCII):
        raise SystemExit("Login did not supply a usable session token")
    headers = {"Cookie": f"session={token}"}
    for path, key in (("/api/profile/me", "userId"), ("/api/stats/me", "gamesPlayed"),
                      ("/api/games?limit=20", "items")):
        if key not in request(args.origin, "GET", path, headers):
            raise SystemExit("The benchmark account did not return the expected web API data")
    fixture = {"token": token}
    if args.game_id is not None:
        game = request(args.origin, "GET", f"/api/games/{args.game_id}", headers)
        if (game.get("mode"), game.get("status"), game.get("timeControl")) != ("local", "in_progress", None):
            raise SystemExit("Use an active untimed local game owned by the benchmark account")
        fixture["gameId"] = str(args.game_id)
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(fixture, file)
    print("Private fixture saved with mode 0600")


if __name__ == "__main__":
    main()
