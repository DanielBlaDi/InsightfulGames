import httpx
import ssl
import os
import time
import uuid
import json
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

def require(r, allowed):
    if r.status_code not in allowed:
        raise RuntimeError(
            f"{r.status_code}: {r.text[:250]}"
        )
    return r.json()

def login(web, mobile):
    credentials = {
        "username": "rl_" + uuid.uuid4().hex[:12],
        "password": "Clave-Segura-123"
    }

    require(web.post("/api/auth/register",
                     json=credentials), (200, 201))

    require(web.post("/api/auth/login",
                     json=credentials), (200,))

    data = require(mobile.post("/auth/login",
                               json=credentials), (200,))
    mobile.headers["Authorization"] = (
        "Bearer " + data["accessToken"]
    )

def blocked(name, r):
    check(name + " HTTP 429", r.status_code == 429,
          r.status_code)

    try:
        code = r.json()["error"]["code"]
    except Exception:
        code = None

    check(name + " error code",
          code == "RATE_LIMIT_EXCEEDED", code)

    retry = r.headers.get("Retry-After", "")
    check(name + " Retry-After",
          retry.isdigit() and int(retry) in range(1, 61),
          retry)

def finish_game(web, mobile, game):
    gid = game["gameId"]

    require(mobile.post(
        f"/games/{gid}/moves",
        json={"uci": "e2e4",
              "expectedVersion": game["version"]}
    ), (200,))

    require(web.post(
        f"/api/games/{gid}/resign",
        json={"side": "black"}
    ), (200,))

    return gid

payload = {"mode": "local", "visibility": "private"}

try:
    with (
        httpx.Client(base_url="https://localhost:8443",
                     verify=ctx, timeout=30) as web,
        httpx.Client(base_url="https://localhost:8443",
                     verify=ctx, timeout=30) as other,
        httpx.Client(base_url="https://localhost:8444",
                     verify=ctx, timeout=30) as mobile,
        httpx.Client(base_url="https://localhost:8444",
                     verify=ctx, timeout=30) as other_mobile
    ):
        login(web, mobile)
        login(other, other_mobile)

        print("\n=== WEB: CREATE GAME ===")
        responses = [
            web.post("/api/games", json=payload)
            for _ in range(5)
        ]
        statuses = [r.status_code for r in responses]

        check("Web first five", statuses == [201]*5,
              statuses)

        blocked("Web sixth",
                web.post("/api/games", json=payload))

        games = [require(r, (201,)) for r in responses]

        r = other.post("/api/games", json=payload)
        check("Web independent user",
              r.status_code == 201, r.status_code)

        other_game = require(r, (201,))

        print("\n=== MOBILE ===")
        statuses = [
            mobile.post("/games", json=payload).status_code
            for _ in range(5)
        ]

        check("Mobile first five",
              statuses == [201]*5, statuses)

        blocked("Mobile sixth",
                mobile.post("/games", json=payload))

        print("\n=== TUTOR ===")
        game_ids = [
            finish_game(web, mobile, g) for g in games
        ]
        other_id = finish_game(
            other, other_mobile, other_game
        )

        statuses = [
            web.post("/api/tutor/analyses",
                     json={"gameId": gid}).status_code
            for gid in game_ids
        ]

        check("Tutor first five",
              all(s in (200, 202) for s in statuses),
              statuses)

        blocked("Tutor sixth", web.post(
            "/api/tutor/analyses",
            json={"gameId": game_ids[0]}
        ))

        r = other.post("/api/tutor/analyses",
                       json={"gameId": other_id})
        check("Tutor independent user",
              r.status_code in (200, 202), r.status_code)

        print("\nWaiting 61 seconds for quota recovery...")
        time.sleep(61)

        print("\n=== QUOTA RECOVERY ===")

        r = web.post("/api/games", json=payload)
        check("Web quota recovered",
              r.status_code == 201, r.status_code)

        r = mobile.post("/games", json=payload)
        check("Mobile quota recovered",
              r.status_code == 201, r.status_code)

        r = web.post("/api/tutor/analyses",
                     json={"gameId": game_ids[0]})
        check("Tutor quota recovered",
              r.status_code in (200, 202), r.status_code)

except Exception as exc:
    check("Execution completed", False, str(exc))

finally:
    passed = sum(r["ok"] for r in results)
    output = Path(__file__).with_name(
        "resultados-complementarios.json"
    )

    output.write_text(
        json.dumps(results, indent=2),
        encoding="utf-8"
    )

    print(f"\n{passed}/{len(results)} checks passed")
    print(output)

raise SystemExit(0 if all(r["ok"] for r in results)
                 else 1)
