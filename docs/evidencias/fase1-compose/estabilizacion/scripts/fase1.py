#!/usr/bin/env python3
"""Pruebas de estabilización y recuperación de la Fase 1 contra el stack de Docker Compose en marcha.

    pip install 'websockets<14' httpx
    python3 fase1.py <salida.json> <grupo> [<grupo>...]      (grupos: ver GROUPS al final)

Entra por los WAF (HTTPS/WSS, certificado verificado). Solo crea usuarios f1_*; para y arranca servicios del proyecto,
nunca borra volúmenes. Lee .env para los puertos; no escribe credenciales en la salida.
"""
import asyncio, json, os, ssl, subprocess, sys, time, uuid, traceback
from datetime import datetime, timezone
from pathlib import Path
import httpx, websockets

REPO = Path(os.environ.get("REPO", Path.cwd()))
ENV = dict(l.split("=", 1) for l in (REPO / ".env").read_text().splitlines() if "=" in l and not l.startswith("#"))
CA = str(REPO / ENV["EDGE_TLS_DIR"] / "tls.crt")          # certificado de desarrollo autofirmado
WEB = f"https://localhost:{ENV['FRONTEND_HTTPS_PORT']}"; MOB = f"https://localhost:{ENV['MOBILE_HTTPS_PORT']}"
ORIGIN = WEB
GL = "http://10.20.3.13:8082/internal/logic"               # solo desde el host, red interna de Compose
CTX = ssl.create_default_context(cafile=CA)
PW = "Clave-Segura-123"
results = []; group = ""

def now(): return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
def log(m): print(f"{now()} {m}", flush=True)
def check(name, ok, detail=""):
    results.append({"grupo": group, "prueba": name, "ok": bool(ok), "detalle": str(detail)[:400], "hora": now()})
    log(("OK   " if ok else "FALLO") + f" [{group}] {name}" + (f" — {str(detail)[:300]}" if detail != "" else ""))
    return bool(ok)
def info(name, detail): results.append({"grupo": group, "prueba": name, "ok": None, "detalle": str(detail)[:400], "hora": now()}); log(f"DATO  [{group}] {name}: {detail}")

def sh(*a, timeout=240):
    r = subprocess.run(a, capture_output=True, text=True, timeout=timeout, cwd=REPO); return r.returncode, r.stdout.strip(), r.stderr.strip()
def dc(*a, timeout=400): return sh("docker", "compose", *a, timeout=timeout)
def health(c): return sh("docker", "inspect", "-f", "{{.State.Status}}/{{if .State.Health}}{{.State.Health.Status}}{{end}}", c)[1]
def restarts(c): return int(sh("docker", "inspect", "-f", "{{.RestartCount}}", c)[1])
def wait(fn, secs, every=1.0):
    t = time.monotonic()
    while True:
        try: v = fn()
        except Exception: v = None
        if v: return v, round(time.monotonic() - t, 1)
        if time.monotonic() - t > secs: return None, round(time.monotonic() - t, 1)
        time.sleep(every)
def wait_health(c, st="running/healthy", secs=180): return wait(lambda: health(c) == st, secs)
def all_healthy(secs=300):
    def f():
        s = sh("docker", "compose", "ps", "-a", "--format", "{{.Name}} {{.State}} {{.Health}}")[1].splitlines()
        return len(s) == 22 and all(x.endswith("running healthy") for x in s)
    return wait(f, secs, 2)

def mongo(js, c="mongo-db"):
    rc, o, e = sh("docker", "exec", c, "bash", "-c", 'mongosh --quiet -u "$MONGO_INITDB_ROOT_USERNAME" -p "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin "$MONGO_APP_DATABASE" --eval "$0"', f"print(JSON.stringify({js}))")
    return json.loads(o.splitlines()[-1])
def pg(q): return sh("docker", "exec", "postgres-profile-db", "sh", "-c", 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "$0"', q)[1]
def my(q): return sh("docker", "exec", "mysql-db", "bash", "-c", 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N "$MYSQL_DATABASE" -e "$0"', q)[1]
def queues():
    o = sh("docker", "exec", "rabbitmq-broker", "rabbitmqctl", "-q", "--no-table-headers", "list_queues", "name", "messages", "consumers")[1]
    return {l.split()[0]: (int(l.split()[1]), int(l.split()[2])) for l in o.splitlines() if len(l.split()) == 3}
def dlqs(): return {k: v[0] for k, v in queues().items() if k.endswith(".dlq") and v[0]}

http = httpx.Client(verify=CTX, timeout=70)
def req(m, url, tok=None, **k):
    h = k.pop("headers", {});
    if tok: h["Authorization"] = f"Bearer {tok}"
    http.cookies.clear()  # la cookie de sesión tiene prioridad sobre Bearer: cada petición usa solo su token
    try: return http.request(m, url, headers=h, **k)
    except httpx.HTTPError as e: return httpx.Response(599, text=type(e).__name__)
class User:
    def __init__(s, name=None):
        s.name = name or "f1_" + uuid.uuid4().hex[:10]; s.reg = req("POST", WEB + "/api/auth/register", json={"username": s.name, "password": PW}); s.login()
    def login(s):
        r = req("POST", WEB + "/api/auth/login", json={"username": s.name, "password": PW}); s.login_status = r.status_code
        s.tok = r.json().get("accessToken") if r.status_code == 200 else None
        if s.tok:
            import base64; p = s.tok.split(".")[1]; s.id = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))["sub"]
        return r
    def web(s, m, p, **k): return req(m, WEB + "/api" + p, s.tok, **k)
    def mob(s, m, p, **k): return req(m, MOB + p, s.tok, **k)
    def stats(s):
        r = s.web("GET", "/stats/me"); return r.json() if r.status_code == 200 else {"status": r.status_code}

def ws(user, path, origin=ORIGIN):
    return websockets.connect(WEB.replace("https", "wss") + "/api/ws" + path, ssl=CTX, origin=origin, extra_headers={"Cookie": f"session={user.tok}"}, open_timeout=20, close_timeout=2)
async def until(c, pred, secs=20):
    end = time.monotonic() + secs
    while True:
        m = json.loads(await asyncio.wait_for(c.recv(), max(0.1, end - time.monotonic())))
        if pred(m): return m
is_state = lambda v=None: (lambda m: m.get("type") == "state" and (v is None or m["state"]["version"] >= v))

def mk_local(u, moves=()):
    g = u.web("POST", "/games", json={"mode": "local"}).json()
    for mv in moves: g = u.mob("POST", f"/games/{g['gameId']}/moves", json={"uci": mv, "expectedVersion": g["version"]}).json()
    return g
def mk_match(a, b=None, minutes=5):
    r = a.web("POST", "/matches", json={"creatorColor": "white", "timeControl": {"minutes": minutes}}, headers={"Idempotency-Key": uuid.uuid4().hex})
    mid = r.json()["matchId"]
    if b: j = b.web("POST", f"/matches/{mid}/join"); assert j.status_code == 200, j.text
    return mid
def game(mid): return mongo(f"db.games.findOne({{matchId:'{mid}'}})")
def ev_count(eid): return int(pg(f"select count(*) from processed_events where event_id='{eid}'") or -1)
def wait_profile(u, s=30): return wait(lambda: u.web("GET", "/profile/me").status_code == 200, s)
def wait_stats(u, secs, **exp): return wait(lambda: all(u.stats().get(k) == v for k, v in exp.items()), secs)
def stat_keys(u): log(f"stats {u.stats()}")

# ---------------------------------------------------------------- funcional
def funcional():
    check("22 servicios sanos", all_healthy(5)[0])
    a, b = User(), User()
    check("registro y login web", a.reg.status_code == 201 and a.login_status == 200, (a.reg.status_code, a.login_status))
    ok, t = wait_profile(a); check("user.registered crea el perfil (Auth → RabbitMQ → Profile)", ok, f"{t}s")
    m = req("POST", MOB + "/auth/login", json={"username": a.name, "password": PW}); check("login móvil", m.status_code == 200, m.status_code)
    h = a.mob("GET", "/home"); check("inicio móvil agrega perfil, stats e historial", h.status_code == 200 and h.json()["unavailable"] == [], h.text[:150])
    g = mk_local(a, ["f2f3", "e7e5", "g2g4"]); g = a.mob("POST", f"/games/{g['gameId']}/moves", json={"uci": "d8h4", "expectedVersion": g["version"]}).json()
    check("partida local móvil hasta mate", g.get("endReason") == "checkmate" and g.get("result") == "black", (g.get("result"), g.get("endReason")))
    bad = a.mob("POST", f"/games/{g['gameId']}/moves", json={"uci": "e2e4", "expectedVersion": g["version"]}); check("jugada sobre partida terminada rechazada", bad.status_code == 422, bad.text[:120])

    async def bot():
        gb = a.web("POST", "/games", json={"mode": "vs_bot", "playerColor": "white", "botLevel": 3}).json()
        async with ws(a, f"/games/{gb['gameId']}") as c:
            s = await until(c, is_state()); v = s["state"]["version"]; t = time.monotonic()
            await c.send(json.dumps({"type": "move", "uci": "e2e4", "expectedVersion": v})); s = await until(c, is_state(v + 2), 30)
            check("partida contra el bot por WebSocket: el bot responde", s["state"]["turn"] == "white", f"{time.monotonic()-t:.2f}s")
            await c.send(json.dumps({"type": "move", "uci": "e2e5", "expectedVersion": s["state"]["version"]})); r = await until(c, lambda m: m["type"] == "move_rejected")
            check("jugada ilegal → move_rejected", True, r["code"])
        a.web("POST", f"/games/{gb['gameId']}/resign")
    asyncio.run(bot())

    key = uuid.uuid4().hex; body = {"creatorColor": "white", "timeControl": {"minutes": 5}}
    r1 = a.web("POST", "/matches", json=body, headers={"Idempotency-Key": key}); r2 = a.web("POST", "/matches", json=body, headers={"Idempotency-Key": key})
    check("creación multijugador idempotente", r1.json()["matchId"] == r2.json()["matchId"] and r2.headers.get("idempotency-replayed") == "true")
    r3 = a.web("POST", "/matches", json={**body, "creatorColor": "black"}, headers={"Idempotency-Key": key}); check("misma clave con otro contenido → 409", r3.status_code == 409, r3.text[:120])
    mid = r1.json()["matchId"]; b.web("POST", f"/matches/{mid}/join")
    async def mp():
        async with ws(a, f"/matches/{mid}") as ca, ws(b, f"/matches/{mid}") as cb:
            v = (await until(ca, is_state()))["state"]["version"]; await until(cb, is_state())
            await ca.send(json.dumps({"type": "move", "uci": "e2e4", "expectedVersion": v})); s = await until(cb, is_state(v + 1))
            await cb.send(json.dumps({"type": "move", "uci": "e7e5", "expectedVersion": s["state"]["version"]})); await until(ca, is_state(v + 2))
            await cb.send(json.dumps({"type": "resign"})); o1 = await until(ca, lambda m: m["type"] == "game_over"); o2 = await until(cb, lambda m: m["type"] == "game_over")
            check("multijugador: jugadas y game_over llegan a los dos", o1["result"] == o2["result"] == "white", o1)
    asyncio.run(mp())
    ok, t = wait_stats(b, 30, losses=1); check("estadísticas tras la partida (Game Logic → RabbitMQ → Profile)", ok, f"{t}s {b.stats()}")

    an = a.web("POST", "/tutor/analyses", json={"gameId": g["gameId"], "language": "es", "detailLevel": "brief", "depth": 8}); aid = an.json().get("analysisId")
    ok, t = wait(lambda: a.web("GET", f"/tutor/analyses/{aid}").json().get("status") == "completed", 120, 2); check("análisis del tutor completado", ok, f"{t}s")
    res = a.web("GET", f"/tutor/analyses/{aid}/result"); check("resultado del análisis legible", res.status_code == 200 and res.json().get("explanation"), res.status_code)
    async def bad_origin():
        try:
            async with ws(a, f"/matches/{mid}", origin="https://evil.example") as c: await c.recv()
        except websockets.ConnectionClosed as e: return e.rcvd.code if e.rcvd else None
    c = asyncio.run(bad_origin()); check("origen ajeno por el gateway → 4403", c == 4403, c)
    async def hub(url, origin):
        try:
            async with websockets.connect(url, origin=origin, extra_headers={"X-User-Id": a.id}, open_timeout=10) as c: await asyncio.wait_for(c.recv(), 5); return "aceptado"
        except Exception as e: return getattr(e, "status_code", None) or type(e).__name__
    gl = mk_local(a)["gameId"]; ml = mk_match(a, b)
    for n, u in (("Single Player", f"ws://10.20.3.14:8083/internal/single-player/ws/games/{gl}"), ("Multiplayer", f"ws://10.20.3.15:8084/internal/multiplayer/ws/matches/{ml}")):
        r = [asyncio.run(hub(u, o)) for o in ("https://evil.example", None, ORIGIN)]; check(f"{n}: hub rechaza origen ajeno y acepta sin Origin y el permitido", r[0] == 403 and r[1] == r[2] == "aceptado", r)
    b.web("POST", f"/matches/{ml}/resign")
    d = b.web("DELETE", "/auth/account"); check("borrado de cuenta (saga completa)", d.status_code == 204, d.status_code); check("login de la cuenta borrada → 401", b.login().status_code == 401, b.login_status)

# ---------------------------------------------------------------- concurrencia
def concurrencia(urls=None):
    urls = urls or [GL]; a, b = User(), User(); wait_profile(a)
    async def burst(calls):
        async with httpx.AsyncClient(timeout=40, limits=httpx.Limits(max_connections=60)) as c: return await asyncio.gather(*(c.request(m, u, json=j) for m, u, j in calls))
    wins = []; codes = {}
    for _ in range(30):
        g = mk_local(a); rs = asyncio.run(burst([("POST", f"{urls[i % len(urls)]}/games/{g['gameId']}/moves", {"uci": mv, "expectedVersion": g["version"]}) for i, mv in enumerate(["e2e4", "d2d4", "g1f3", "c2c4"] * 2)]))
        wins.append(sum(r.status_code == 200 for r in rs))
        for r in rs: codes[r.status_code] = codes.get(r.status_code, 0) + 1
        d = mongo(f"(x=>({{v:x.version,n:x.moves.length}}))(db.games.findOne({{_id:'{g['gameId']}'}}))")
        if d != {"v": g["version"] + 1, "n": 1}: wins[-1] = f"estado {d}"
    check(f"8 jugadas simultáneas × 30 partidas, {len(urls)} instancia(s): un solo ganador", wins == [1] * 30, f"{codes}")
    for r in range(5):
        k, body = uuid.uuid4().hex, None
        j = {"mode": "multiplayer", "timeControl": {"minutes": 5}, "visibility": "private", "botLevel": None, "participants": [{"userId": a.id, "color": "white"}], "creationKey": k, "requestFingerprint": "x"}
        rs = asyncio.run(burst([("POST", f"{urls[i % len(urls)]}/games", {**j, "matchId": str(uuid.uuid4())}) for i in range(12)]))
        n = mongo(f"db.games.countDocuments({{creationKey:'{k}'}})"); ids = {x.json().get("gameId") for x in rs}; st = sorted(x.status_code for x in rs)
        if not (n == 1 and len(ids) == 1 and st == [200] * 11 + [201]): check("12 creaciones simultáneas → 1 partida", False, (n, len(ids), st)); break
    else: check("12 creaciones simultáneas con la misma clave × 5 → 1 partida cada vez", True)
    oks = 0
    for _ in range(10):
        mid = mk_match(a, b); gid = game(mid)["_id"]; rs = asyncio.run(burst([("POST", f"{urls[i % len(urls)]}/games/{gid}/resign", {"side": s}) for i, s in enumerate(["white", "black"] * 4)])); oks += sum(r.status_code == 200 for r in rs) == 1
    check("rendiciones simultáneas de ambos bandos × 10: una sola se acepta", oks == 10, oks)
    ok, t = wait(lambda: b.stats().get("gamesPlayed") == 10, 40); check("10 partidas terminadas cuentan exactamente 10 en estadísticas", ok, b.stats())

# ---------------------------------------------------------------- vencimientos
def vencimientos():
    a, b = User(), User(); wait_profile(b)
    dc("stop", "timeout-worker"); mid = mk_match(a, b, 1); w = mk_match(a); log("espera de 190 s con el worker parado (partida en curso con reloj vencido y más de 3 min de antigüedad)")
    time.sleep(190); ex = httpx.get(GL + "/games/expired?limit=100", timeout=30).json(); ids = {game(mid)["_id"]: "timeout", game(w)["_id"]: "expired"}
    got = {e["gameId"]: e["reason"] for e in ex if e["gameId"] in ids}; check("P1: motivo correcto según el estado", got == ids, got)
    dc("start", "timeout-worker"); ok, t = wait(lambda: game(mid)["status"] == game(w)["status"] == "finished", 90); m, x = game(mid), game(w)
    check("P1: el worker cierra la partida en curso por reloj", m["endReason"] == "timeout" and m["result"] == "black", (m["result"], m["endReason"], f"{t}s tras arrancar"))
    check("partida en espera caducada", x["endReason"] == "expired" and x["result"] is None, x["endReason"])
    ok, t = wait_stats(b, 30, wins=1); check("la victoria por reloj llega a estadísticas", ok, b.stats())

# ---------------------------------------------------------------- caídas
def rabbit():
    a, b = User(), User(); wait_profile(a); wait_profile(b); mid = mk_match(a, b); d0 = dlqs()
    dc("stop", "rabbitmq"); c = None
    r = a.web("POST", f"/matches/{mid}/resign"); check("sin RabbitMQ la partida termina igual", r.status_code == 200, r.status_code)
    g = game(mid); check("evento pendiente en el outbox", g.get("finishedEventPublished") is False)
    c = User(); check("sin RabbitMQ se puede registrar e iniciar sesión", c.reg.status_code == 201 and c.login_status == 200, (c.reg.status_code, c.login_status))
    lg = mk_local(a, ["e2e4"]); a.mob("POST", f"/games/{lg['gameId']}/resign", json={"side": "black"})
    an = a.web("POST", "/tutor/analyses", json={"gameId": lg["gameId"], "language": "es", "detailLevel": "brief", "depth": 8}); check("sin RabbitMQ el Tutor acepta el análisis", an.status_code in (200, 202), an.status_code); aid = an.json().get("analysisId")
    ok, t = wait(lambda: a.web("GET", f"/tutor/analyses/{aid}").json().get("status") == "completed", 60 * int(ENV["ANALYSIS_STALE_MINUTES"]) + 60, 5); check("el worker lo recoge por sondeo, sin broker, pasado ANALYSIS_STALE_MINUTES", ok, f"{t}s")
    time.sleep(40); st = {s: health(s) for s in ("game-logic-component", "auth-component", "profile-stats-component", "single-player-component", "multiplayer-component", "tutor-component", "analysis-worker")}
    check("los servicios siguen sanos sin RabbitMQ", all(v == "running/healthy" for v in st.values()), {k: v for k, v in st.items() if v != "running/healthy"})
    dc("start", "rabbitmq"); t0 = time.monotonic()
    ok, _ = wait(lambda: game(mid)["finishedEventPublished"], 180); check("el evento pendiente se publica al volver", ok, f"{time.monotonic()-t0:.0f}s tras arrancar")
    ok, _ = wait_stats(a, 120, losses=1); check("estadísticas aplicadas una sola vez", ok and ev_count(g["finishedEventId"]) == 1, a.stats())
    ok, t = wait_profile(c, 120); check("el perfil del usuario registrado durante la caída se crea", ok, f"{t}s")
    ok, _ = wait(lambda: len([1 for k, v in queues().items() if v[1] == 1]) == 5, 120); check("los 5 consumidores se reconectan", ok, f"{time.monotonic()-t0:.0f}s"); check("sin mensajes nuevos en .dlq", dlqs() == d0, dlqs())

def mongodb():
    a, b = User(), User(); wait_profile(a); g = mk_local(a, ["e2e4", "e7e5"]); gid = g["gameId"]; rc0 = restarts("game-logic-component")
    dc("stop", "mongo"); t0 = time.monotonic(); r = a.mob("POST", f"/games/{gid}/moves", json={"uci": "g1f3", "expectedVersion": g["version"]}); check("sin MongoDB la jugada falla con 5xx controlado", r.status_code in (502, 503, 504), (r.status_code, r.text[:120], f"{time.monotonic()-t0:.1f}s"))
    ok, t = wait(lambda: health("game-logic-component").endswith("unhealthy"), 240); check("Game Logic pasa a no sano", ok, f"{time.monotonic()-t0:.0f}s")
    check("login sigue disponible", a.login().status_code == 200); check("Game Logic no se reinicia", restarts("game-logic-component") == rc0 and health("game-logic-component").startswith("running"))
    dc("start", "mongo"); t0 = time.monotonic(); ok, _ = wait_health("game-logic-component"); check("Game Logic se recupera solo", ok, f"{time.monotonic()-t0:.0f}s")
    s = a.web("GET", f"/games/{gid}").json(); log(f"versión tras la caída {s['version']} (antes {g['version']})"); check("la partida conserva sus jugadas", s["version"] in (g["version"], g["version"] + 1) and len(s["moves"]) == s["version"], (s["version"], len(s["moves"])))
    r = a.mob("POST", f"/games/{gid}/moves", json={"uci": "b1c3" if s["turn"] == "white" else "b8c6", "expectedVersion": s["version"]}); check("se puede seguir jugando", r.status_code == 200, r.text[:100])

def mysql():
    a = User(); wait_profile(a); keep = a.tok; tok = User.__new__(User); rc = restarts("auth-component"); dc("stop", "mysql"); t0 = time.monotonic()
    r = a.login(); check("sin MySQL el login falla con 5xx controlado", r.status_code >= 500 and r.status_code != 599, (r.status_code, r.text[:120], f"{time.monotonic()-t0:.1f}s"))
    tok.tok, g = keep, None
    g = mk_local(tok, ["e2e4"]); check("una sesión ya emitida sigue sirviendo para jugar", g.get("version") == 1, g.get("version"))
    ok, _ = wait(lambda: health("auth-component").endswith("unhealthy"), 240); check("Auth pasa a no sano", ok, f"{time.monotonic()-t0:.0f}s")
    dc("start", "mysql"); t0 = time.monotonic(); ok, _ = wait_health("auth-component"); check("Auth se recupera solo", ok and restarts("auth-component") == rc, f"{time.monotonic()-t0:.0f}s"); check("el usuario sigue existiendo", a.login().status_code == 200)

def postgres(down=0):
    a, b = User(), User(); wait_profile(a); wait_profile(b); mid = mk_match(a, b); d0 = dlqs(); dc("stop", "postgres-profile"); t0 = time.monotonic()
    r = a.web("POST", f"/matches/{mid}/resign"); check("sin PostgreSQL la partida termina", r.status_code == 200, r.status_code); n = User(); check("sin PostgreSQL se puede registrar", n.reg.status_code == 201, n.reg.status_code)
    r = a.web("GET", "/stats/me"); check("estadísticas fallan con 5xx controlado", r.status_code in (500, 502, 503, 504), (r.status_code, r.text[:100]))
    if down <= 60: time.sleep(max(0, down - (time.monotonic() - t0)))
    else:
        ok, _ = wait(lambda: health("profile-stats-component").endswith("unhealthy"), 240); check("Profile pasa a no sano", ok, f"{time.monotonic()-t0:.0f}s")
        ok, _ = wait(lambda: sum(dlqs().values()) >= sum(d0.values()) + 2, max(1, down - (time.monotonic() - t0)), 5); info(f"eventos en .dlq durante la caída", (dlqs(), f"{time.monotonic()-t0:.0f}s"))
    dc("start", "postgres-profile"); t1 = time.monotonic(); ok, _ = wait_health("profile-stats-component"); check("Profile se recupera solo", ok, f"caída de {t1-t0:.0f}s; sano {time.monotonic()-t1:.0f}s tras arrancar")
    ok, t = wait_stats(a, 90, losses=1); check(f"la derrota se aplica tras una caída de {t1-t0:.0f}s", ok, (a.stats(), dlqs())); ok, t = wait_profile(n, 30); check(f"el perfil del usuario nuevo se crea tras una caída de {t1-t0:.0f}s", ok, n.web("GET", "/profile/me").text[:120])

def mongo_analysis():
    a = User(); g = mk_local(a, ["e2e4", "e7e5"]); a.mob("POST", f"/games/{g['gameId']}/resign", json={"side": "white"}); dc("stop", "mongo-analysis"); t0 = time.monotonic()
    r = a.web("POST", "/tutor/analyses", json={"gameId": g["gameId"], "language": "es", "detailLevel": "brief", "depth": 8}); check("sin su base el Tutor responde 5xx controlado", r.status_code in (500, 502, 503, 504), (r.status_code, r.text[:120]))
    ok, _ = wait(lambda: health("tutor-component").endswith("unhealthy"), 200); check("Tutor pasa a no sano", ok, f"{time.monotonic()-t0:.0f}s"); check("el juego no se ve afectado", mk_local(a, ["d2d4"]).get("version") == 1)
    dc("start", "mongo-analysis"); t0 = time.monotonic(); ok, _ = wait_health("tutor-component"); check("Tutor se recupera solo", ok, f"{time.monotonic()-t0:.0f}s")
    r = a.web("POST", "/tutor/analyses", json={"gameId": g["gameId"], "language": "es", "detailLevel": "brief", "depth": 8}); aid = r.json().get("analysisId"); ok, t = wait(lambda: a.web("GET", f"/tutor/analyses/{aid}").json().get("status") == "completed", 120, 2); check("el análisis se completa después", ok, f"{t}s")

# ---------------------------------------------------------------- procesos
def kill(c): sh("docker", "kill", "-s", "KILL", c); return sh("docker", "start", c)
def multiplayer():
    a, b = User(), User(); wait_profile(a); wait_profile(b); m1, m2 = mk_match(a, b), mk_match(a, b)
    async def run():
        ca, cb = await ws(a, f"/matches/{m1}"), await ws(b, f"/matches/{m1}"); v = (await until(ca, is_state()))["state"]["version"]
        await ca.send(json.dumps({"type": "move", "uci": "e2e4", "expectedVersion": v})); await until(cb, is_state(v + 1))
        await asyncio.to_thread(kill, "multiplayer-component"); t0 = time.monotonic()
        try:
            while True: await asyncio.wait_for(cb.recv(), 10)
        except websockets.ConnectionClosed as e: check("SIGKILL de Multiplayer: el cliente recibe el cierre", True, e.rcvd.code if e.rcvd else "1006")
        except asyncio.TimeoutError: check("SIGKILL de Multiplayer: el cliente recibe el cierre", False)
        await asyncio.to_thread(wait_health, "multiplayer-component")
        async with ws(a, f"/matches/{m1}") as ca, ws(b, f"/matches/{m1}") as cb:
            s = await until(cb, is_state()); check("al reconectar, la partida sigue donde estaba", s["state"]["version"] == v + 1, s["state"]["version"])
            await cb.send(json.dumps({"type": "move", "uci": "e7e5", "expectedVersion": v + 1})); await until(ca, is_state(v + 2)); check("se puede seguir jugando tras reconectar", True)
            await asyncio.sleep(0); g, t = await asyncio.to_thread(wait, lambda: game(m2)["status"] == "finished", 60)
            x = game(m2); check("P5: la partida a la que nadie vuelve se cierra por abandono", x["endReason"] == "abandonment" and x["result"] == "black", (x["endReason"], x["result"], f"{time.monotonic()-t0:.0f}s tras reiniciar (ventana {ENV['RECONNECT_WINDOW_SECONDS']}s)"))
            check("P5: la partida con los dos conectados no se cierra", game(m1)["status"] == "in_progress")
            await ca.send(json.dumps({"type": "resign"})); await until(cb, lambda m: m["type"] == "game_over")
    asyncio.run(run())

def gamelogic():
    a, b = User(), User(); wait_profile(a); mid = mk_match(a, b); g = mk_local(a, ["e2e4"])
    dc("stop", "rabbitmq"); a.web("POST", f"/matches/{mid}/resign"); pend = game(mid)["finishedEventPublished"]; kill("game-logic-component"); t0 = time.monotonic(); dc("start", "rabbitmq")
    r = a.web("GET", f"/games/{g['gameId']}"); info("respuesta durante el reinicio de Game Logic", (r.status_code, r.text[:100])); ok, _ = wait_health("game-logic-component"); check("SIGKILL de Game Logic: vuelve sano", ok, f"{time.monotonic()-t0:.0f}s")
    r = a.mob("POST", f"/games/{g['gameId']}/moves", json={"uci": "e7e5", "expectedVersion": g["version"]}); check("la partida sigue tras el reinicio", r.status_code == 200, r.status_code)
    ok, _ = wait_stats(b, 120, wins=1, gamesPlayed=1); check("el evento pendiente sobrevive a SIGKILL con el broker caído", pend is False and ok, b.stats())

def singleplayer():
    a = User(); g = a.web("POST", "/games", json={"mode": "vs_bot", "playerColor": "white", "botLevel": 3}).json()
    async def run():
        async with ws(a, f"/games/{g['gameId']}") as c:
            v = (await until(c, is_state()))["state"]["version"]; await asyncio.to_thread(kill, "single-player-component"); await asyncio.to_thread(wait_health, "single-player-component")
        async with ws(a, f"/games/{g['gameId']}") as c:
            await until(c, is_state()); await c.send(json.dumps({"type": "move", "uci": "e2e4", "expectedVersion": v})); await until(c, is_state(v + 2), 30); check("SIGKILL de Single Player: se reconecta y el bot responde", True)
            dc("stop", "botcito-component"); await c.send(json.dumps({"type": "move", "uci": "d2d4", "expectedVersion": v + 2})); m = await until(c, lambda m: m["type"] == "error", 40); check("Botcito caído: error controlado y la jugada humana se conserva", True, m["code"])
            dc("start", "botcito-component"); wait_health("botcito-component")
        async with ws(a, f"/games/{g['gameId']}") as c: s = await until(c, is_state(v + 4), 40); check("Botcito de vuelta: al reconectar, el bot retoma su turno", s["state"]["turn"] == "white", s["state"]["version"])
    asyncio.run(run())

def analisis():
    a = User(); g = mk_local(a, "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6 b5a4 g8f6 e1g1 f8e7 f1e1 b7b5 a4b3 d7d6 c2c3 e8g8 h2h3 c6a5 b3c2 c7c5 d2d4 d8c7".split()); a.mob("POST", f"/games/{g['gameId']}/resign", json={"side": "white"})
    r = a.web("POST", "/tutor/analyses", json={"gameId": g["gameId"], "language": "es", "detailLevel": "brief", "depth": 18}); aid = r.json()["analysisId"]; st = lambda: a.web("GET", f"/tutor/analyses/{aid}").json().get("status")
    ok, _ = wait(lambda: st() in ("processing", "running", "in_progress"), 30, .2); s = st(); kill("analysis-worker"); t0 = time.monotonic(); info("estado al matar el worker", s)
    ok, _ = wait(lambda: st() in ("completed", "failed"), 600, 3); check("SIGKILL del Analysis Worker a mitad: el análisis se completa", st() == "completed", (st(), f"{time.monotonic()-t0:.0f}s (ANALYSIS_STALE_MINUTES={ENV['ANALYSIS_STALE_MINUTES']})"))

def autorestart():
    """El proceso termina por sí mismo (SIGTERM desde dentro, no docker stop): actúa restart: unless-stopped."""
    for c in ("game-logic-component", "auth-component", "profile-stats-component", "single-player-component", "timeout-worker", "multiplayer-component", "tutor-component", "analysis-worker", "api-gateway-component", "api-gateway-mobile"):
        n = restarts(c); sh("docker", "exec", c, "sh", "-c", "kill -TERM 1"); t0 = time.monotonic(); ok, _ = wait(lambda: restarts(c) > n, 45, .5); ok2, _ = wait_health(c); check(f"{c}: Docker lo reinicia y vuelve sano", ok and ok2, f"{time.monotonic()-t0:.0f}s")

SERVICES = dict(l.split() for l in sh("docker", "compose", "ps", "-a", "--format", "{{.Service}} {{.Name}}")[1].splitlines())
def senales():
    for s in ("tutor-component", "analysis-worker", "api-gateway-component", "api-gateway-mobile", "botcito-component", "botcito-analysis-component", "multiplayer-component", "single-player-component", "timeout-worker", "profile-stats-component", "auth-component", "game-logic-component", "frontend", "reverse-proxy-web"):
        t0 = time.monotonic(); dc("stop", s); t = time.monotonic() - t0; code = sh("docker", "inspect", "-f", "{{.State.ExitCode}}", SERVICES[s])[1]; check(f"{s} termina ante SIGTERM sin SIGKILL", code != "137" and t < 10, f"código {code}, {t:.1f}s"); dc("start", s)
    ok, t = all_healthy(); check("todos sanos de nuevo", ok, f"{t}s")

def snap():
    return {"mongo": mongo("({n:db.games.countDocuments(), moves:db.games.aggregate([{$group:{_id:null,m:{$sum:{$size:'$moves'}}}}]).toArray()[0].m, pend:db.games.countDocuments({finishedEventPublished:false})})"), "analyses": mongo("db.analyses.countDocuments()", "mongo-analysis-db"), "users": my("select count(*) from users"), "outbox_pend": my("select count(*) from outbox_events where published_at is null"), "profile": pg("select (select count(*) from profiles),(select count(*) from stats),(select sum(games_played) from stats),(select count(*) from processed_events)"), "dlq": dlqs()}
def _full(name, fn):
    a = User(); wait_profile(a); g = mk_local(a, ["e2e4", "c7c5"]); time.sleep(15); s0 = snap(); fn(); t0 = time.monotonic(); ok, _ = all_healthy(400); check(f"{name}: los 22 servicios vuelven sanos", ok, f"{time.monotonic()-t0:.0f}s")
    wait(lambda: a.web("GET", "/stats/me").status_code == 200, 60); s1 = snap(); check(f"{name}: sin pérdida de datos", s0 == s1, s1 if s0 == s1 else (s0, s1)); check(f"{name}: login y partida previa siguen", a.login().status_code == 200 and a.web("GET", f"/games/{g['gameId']}").json().get("version") == 2)
    b = User(); r, t = wait_profile(b, 60); check(f"{name}: flujo completo tras el arranque (registro → perfil)", r, f"{t}s"); check(f"{name}: .dlq sin cambios", dlqs() == s0["dlq"], dlqs())
def reinicio():
    _full("docker compose restart", lambda: dc("restart")); _full("stop + up -d", lambda: (dc("stop"), dc("up", "-d", timeout=600)))

def secretos():
    names = [k for k in ENV if any(x in k for x in ("PASSWORD", "PASS", "SECRET")) and len(ENV[k]) > 5]; bad = {}
    for c in SERVICES.values():
        r = subprocess.run(["docker", "logs", c], capture_output=True, text=True, errors="replace"); t = r.stdout + r.stderr
        for k in names:
            if ENV[k] in t: bad[f"{c}:{k}"] = t.count(ENV[k])
    check(f"ningún log contiene los {len(names)} secretos de .env", not bad, bad)

GROUPS = dict(funcional=funcional, concurrencia=concurrencia, concurrencia2=lambda: concurrencia(os.environ["GL_URLS"].split(",")), vencimientos=vencimientos, rabbit=rabbit, mongodb=mongodb, mysql=mysql, postgres_corta=lambda: postgres(20), postgres_larga=lambda: postgres(420), mongo_analysis=mongo_analysis, multiplayer=multiplayer, gamelogic=gamelogic, singleplayer=singleplayer, analisis=analisis, autorestart=autorestart, senales=senales, reinicio=reinicio, secretos=secretos)
if __name__ == "__main__":
    out = Path(sys.argv[1])
    for group in sys.argv[2:]:
        log(f"=== {group}")
        try: GROUPS[group]()
        except Exception as e: check("el grupo terminó sin excepción del arnés", False, f"{type(e).__name__}: {e}"); traceback.print_exc()
        finally:
            for s in ("mysql", "mongo", "mongo-analysis", "postgres-profile", "rabbitmq", "botcito-component", "timeout-worker"):
                if not health(SERVICES[s]).startswith("running"): dc("start", s)
            ok, t = all_healthy(300); log(f"stack sano al cerrar el grupo: {bool(ok)} ({t}s)")
            prev = json.loads(out.read_text()) if out.exists() else []; out.write_text(json.dumps(prev + [r for r in results if r["grupo"] == group], ensure_ascii=False, indent=1))
    f = [r for r in results if r["ok"] is False]; log(f"TOTAL {sum(r['ok'] is True for r in results)} OK, {len(f)} fallos"); sys.exit(bool(f))
