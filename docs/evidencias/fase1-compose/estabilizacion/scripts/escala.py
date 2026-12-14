#!/usr/bin/env python3
"""Estado en memoria y escalabilidad horizontal: dos instancias REALES de cada servicio sobre el stack de Compose.

    REPO=<raíz> PYTHONPATH=<websockets<14, httpx> python3 escala.py <salida.json> [<experimento>...]

La segunda instancia es un contenedor temporal (f1x-*) con la misma imagen, red y variables que la del stack; no tiene
alias DNS, así que el tráfico normal sigue yendo a la primera y cada experimento decide a cuál se conecta. OK significa
"el comportamiento esperado de un servicio replicable se cumple"; FALLO, que con dos réplicas no se cumple.
"""
import asyncio, json, os, sys, tempfile, time, traceback, uuid
from pathlib import Path
import fase1 as f
from fase1 import User, check, info, log, sh, wait, mongo, pg, mk_match, mk_local, game, GL, until, is_state, httpx, websockets
MP = "10.20.3.15:8084"; SP = "10.20.3.14:8083"; NET = "insightfulgames_private_back"
QUIET = [m for c in "abcdefgh" for m in (f"{c}2{c}3", f"{c}7{c}6")]

def second(c, port, path):
    env = json.loads(sh("docker", "inspect", c, "--format", "{{json .Config.Env}}")[1]); img = sh("docker", "inspect", c, "--format", "{{.Config.Image}}")[1]
    fd, p = tempfile.mkstemp(); os.write(fd, "\n".join(env).encode()); os.close(fd); n = "f1x-" + c     # 0600; se borra enseguida
    rc, o, e = sh("docker", "run", "-d", "--name", n, "--network", NET, "--env-file", p, img); os.unlink(p); assert rc == 0, e
    ip = sh("docker", "inspect", n, "--format", f'{{{{(index .NetworkSettings.Networks "{NET}").IPAddress}}}}')[1]
    ok, t = wait(lambda: httpx.get(f"http://{ip}:{port}{path}", timeout=3).status_code == 200, 120); assert ok, n; log(f"segunda instancia {n} en {ip}, lista en {t}s"); return f"{ip}:{port}"
def drop(c): sh("docker", "rm", "-f", "f1x-" + c)
def mws(h, mid, u): return websockets.connect(f"ws://{h}/internal/multiplayer/ws/matches/{mid}", extra_headers={"X-User-Id": u.id}, open_timeout=15, close_timeout=2)
def sws(h, gid, u): return websockets.connect(f"ws://{h}/internal/single-player/ws/games/{gid}", extra_headers={"X-User-Id": u.id}, open_timeout=15, close_timeout=2)
async def glpost(gid, op, body):
    async with httpx.AsyncClient(timeout=30) as c: r = await c.post(f"{GL}/games/{gid}/{op}", json=body); r.raise_for_status(); return r.json()
async def post(url, body):
    async with httpx.AsyncClient(timeout=30) as c: return await c.post(url, json=body)
async def got(c, pred, secs):
    try: return await until(c, pred, secs)
    except (asyncio.TimeoutError, websockets.ConnectionClosed): return None

def mp_reparto():
    a, b = User(), User(); B = second("multiplayer-component", 8084, "/health")
    async def run():
        m = mk_match(a, b); g = game(m)
        async with mws(MP, m, a) as ca, mws(B, m, b) as cb:
            await until(ca, is_state()); await until(cb, is_state())
            st = await glpost(g["_id"], "moves", {"uci": "e2e4", "expectedVersion": g["version"]}); await post(f"http://{MP}/internal/multiplayer/matches/{m}/publish", {"state": st})
            ra, rb = await asyncio.gather(got(ca, is_state(st["version"]), 8), got(cb, is_state(st["version"]), 8))
            check("la jugada publicada en la instancia 1 llega al jugador de la instancia 1", ra); check("la jugada publicada en la instancia 1 llega al rival conectado a la instancia 2", rb, "" if rb else "no llegó en 8 s")
        n = 0; N = 10
        for _ in range(N):                                         # fin de partida que solo se conoce por game.finished
            m = mk_match(a, b); gid = game(m)["_id"]
            async with mws(MP, m, a) as ca: await until(ca, is_state()); await glpost(gid, "resign", {"side": "black"}); n += (await got(ca, lambda x: x["type"] == "game_over", 6)) is not None
        check(f"game.finished llega siempre a la instancia que tiene al cliente", n == N, f"{n} de {N}")
    asyncio.run(run())
def mp_arranque():
    """Arrancar una segunda instancia con partidas vivas en la primera (RecoverDeadlines)."""
    a, b = User(), User(); m1, m2 = mk_match(a, b), mk_match(a, b); g2 = game(m2)
    async def run():
        async with f.ws(a, f"/matches/{m1}") as a1, f.ws(b, f"/matches/{m1}") as b1, f.ws(a, f"/matches/{m2}") as a2, f.ws(b, f"/matches/{m2}") as b2:
            for c in (a1, b1, a2, b2): await until(c, is_state())
            await asyncio.to_thread(second, "multiplayer-component", 8084, "/health"); t0 = time.monotonic(); v = g2["version"]; end = None
            mv = [((a2, b2)[i % 2], u) for i, u in enumerate(QUIET)]  # sin repetir posición
            for c, u in mv:                                        # m2: partida activa, una jugada cada 5 s
                await asyncio.sleep(5)
                if game(m2)["status"] == "finished": end = time.monotonic() - t0; break
                await c.send(json.dumps({"type": "move", "uci": u, "expectedVersion": v})); v += 1
            x1, x2 = game(m1), game(m2)
            check("partida quieta con los dos conectados a la instancia 1 sigue viva al arrancar la 2", x1["status"] == "in_progress", (x1["status"], x1.get("endReason"), x1.get("result")))
            check("partida ACTIVA (jugada cada 5 s) con los dos conectados sigue viva", x2["status"] == "in_progress", (x2["status"], x2.get("endReason"), x2.get("result"), f"{len(x2['moves'])} jugadas", f"{end or 0:.0f}s tras arrancar la 2"))
    asyncio.run(run())
def mp_reconexion():
    a, b = User(), User(); m = mk_match(a, b); B = second("multiplayer-component", 8084, "/health")
    async def run():
        async with mws(MP, m, b) as cb:
            ca = await mws(MP, m, a); await until(ca, is_state()); await ca.close()
            async with mws(B, m, a) as ca2:
                await until(ca2, is_state()); await asyncio.sleep(36); x = game(m); check("quien se cae de la instancia 1 y reconecta en la 2 no pierde por abandono", x["status"] == "in_progress", (x["status"], x.get("endReason"), x.get("result")))
    asyncio.run(run())
def sp_reparto():
    a = User(); B = second("single-player-component", 8083, "/health")
    async def run():
        g = mk_local(a)
        async with sws(B, g["gameId"], a) as c:
            await until(c, is_state()); st = await glpost(g["gameId"], "moves", {"uci": "e2e4", "expectedVersion": g["version"]}); await post(f"http://{SP}/internal/single-player/games/{g['gameId']}/publish", {"state": st, "lastMove": "e2e4"})
            r = await got(c, is_state(st["version"]), 8); check("el aviso publicado en la instancia 1 llega al cliente de la instancia 2", r, "" if r else "no llegó en 8 s")
        n = 0; N = 10
        for _ in range(N):
            g = mk_local(a)
            async with sws(SP, g["gameId"], a) as c: await until(c, is_state()); await glpost(g["gameId"], "resign", {"side": "black"}); n += (await got(c, lambda x: x["type"] == "game_over", 6)) is not None
        check("game.finished llega siempre a la instancia que tiene al cliente", n == N, f"{n} de {N}")
    asyncio.run(run())
def gateway():
    a, b = User(), User(); B = second("api-gateway-component", 8080, "/health"); A = "10.20.3.11:8080"
    def gws(h, p, u): return websockets.connect(f"ws://{h}/ws{p}", origin=f.ORIGIN, extra_headers={"Cookie": f"session={u.tok}"}, open_timeout=15, close_timeout=2)
    async def run():
        m = mk_match(a, b)
        async with gws(A, f"/matches/{m}", a) as ca, gws(B, f"/matches/{m}", b) as cb:
            v = (await until(ca, is_state()))["state"]["version"]; await until(cb, is_state()); n = 0
            for i, u in enumerate(QUIET):
                me, ot = (ca, cb) if i % 2 == 0 else (cb, ca); await me.send(json.dumps({"type": "move", "uci": u, "expectedVersion": v})); r = await got(ot, is_state(v + 1), 8); await got(me, is_state(v + 1), 8); n += r is not None; v += 1
                if r and r["state"]["status"] == "finished": break
            check("rivales en gateways distintos con un solo hub: todas las jugadas llegan", n == i + 1, f"{n} de {i+1}")
        w = 0
        for _ in range(10):
            g = mk_local(a)
            async with gws(A, f"/games/{g['gameId']}", a) as c1, gws(B, f"/games/{g['gameId']}", a) as c2:
                await until(c1, is_state()); await until(c2, is_state()); mv = lambda u: json.dumps({"type": "move", "uci": u, "expectedVersion": 0}); await asyncio.gather(c1.send(mv("e2e4")), c2.send(mv("d2d4"))); await asyncio.gather(got(c1, is_state(1), 8), got(c2, is_state(1), 8))
            x = mongo(f"(x=>({{v:x.version,n:x.moves.length}}))(db.games.findOne({{_id:'{g['gameId']}'}}))"); w += x == {"v": 1, "n": 1}
        check("jugadas simultáneas por dos gateways (locks locales) × 10: solo una se aplica", w == 10, f"{w} de 10")
    asyncio.run(run())

class Tap:
    """Cola temporal que copia los eventos para contar publicaciones repetidas."""
    def __enter__(s):
        s.q = "f1.tap." + uuid.uuid4().hex[:6]; s.adm("declare", "queue", f"name={s.q}", "durable=false")
        for ex, k in (("user.events", "user.registered"), ("game.events", "game.finished")): s.adm("declare", "binding", f"source={ex}", f"destination={s.q}", f"routing_key={k}")
        return s
    def adm(s, *a): rc, o, e = sh("docker", "exec", "rabbitmq-broker", "bash", "-c", 'rabbitmqadmin -q -f raw_json -u "$RABBITMQ_DEFAULT_USER" -p "$RABBITMQ_DEFAULT_PASS" "$@"', "_", *a); assert rc == 0, (o, e); return o
    def events(s): return [json.loads(m["payload"]) for m in json.loads(s.adm("get", f"queue={s.q}", "ackmode=ack_requeue_true", "count=2000") or "[]")]
    def __exit__(s, *a): s.adm("delete", "queue", f"name={s.q}")

def auth_profile():
    second("profile-stats-component", 8087, "/ready"); B = second("auth-component", 8081, "/ready"); A = "10.20.3.12:8081"; names = ["f1_" + uuid.uuid4().hex[:10] for _ in range(60)]; d0 = f.dlqs()
    async def reg():
        async with httpx.AsyncClient(timeout=60) as c: return await asyncio.gather(*(c.post(f"http://{(A, B)[i % 2]}/internal/auth/register", json={"username": n, "password": f.PW}) for i, n in enumerate(names)))
    with Tap() as t:
        rs = asyncio.run(reg()); ok = sum(r.status_code == 201 for r in rs); info("registros aceptados", f"{ok} de 60"); inl = ",".join(f"'{n}'" for n in names)
        done, s = wait(lambda: int(pg(f"select count(*) from profiles where username in ({inl})")) == ok, 60); check("Auth ×2 y Profile ×2: un perfil por registro", done, f"{s}s"); time.sleep(4)
        ev = [e["eventId"] for e in t.events() if e.get("username") in names]; info("publicaciones repetidas por los dos relays de Auth", f"{len(ev)} mensajes para {len(set(ev))} eventos"); check("ningún evento de registro se pierde", len(set(ev)) == ok)
    users = int(pg(f"select count(*) from stats s join profiles p using(user_id) where p.username in ({inl})")); check("una sola fila de estadísticas por usuario", users == ok, users)
    a, b = User(), User(); f.wait_profile(b)
    e = {"eventId": str(uuid.uuid4()), "eventType": "game.finished", "occurredAt": f.now(), "gameId": str(uuid.uuid4()), "matchId": str(uuid.uuid4()), "mode": "multiplayer", "participants": [{"userId": b.id, "color": "white"}], "result": "white", "endReason": "checkmate", "finishedAt": f.now()}
    for _ in range(12): Tap.adm(None, "publish", "exchange=amq.default", "routing_key=profile.game-finished", "payload=" + json.dumps(e))
    ok, _ = f.wait_stats(b, 30, gamesPlayed=1); time.sleep(8); check("el mismo game.finished entregado 12 veces a Profile ×2 suma una sola vez", b.stats().get("gamesPlayed") == 1, b.stats()); check(".dlq sin cambios", f.dlqs() == d0, f.dlqs())
def timeouts():
    a, b = User(), User(); second("timeout-worker", 8088, "/health")
    with Tap() as t:
        ms = [mk_match(a, b, 1) for _ in range(15)]; ok, s = wait(lambda: mongo("db.games.countDocuments({matchId:{$in:%s},status:'finished',endReason:'timeout'})" % json.dumps(ms)) == 15, 120, 2); check("timeout-worker ×2: las 15 partidas vencidas se cierran por reloj", ok, f"{s}s"); time.sleep(8)
        ev = [e["eventId"] for e in t.events() if e.get("matchId") in ms]; check("un solo evento de fin por partida", len(ev) == len(set(ev)) == 15, f"{len(ev)} mensajes, {len(set(ev))} eventos")
    vs = mongo("db.games.distinct('version',{matchId:{$in:%s}})" % json.dumps(ms)); check("cada partida se cerró una sola vez (versión 2)", vs == [2], vs); ok, _ = f.wait_stats(b, 30, wins=15); check("15 victorias en estadísticas", ok, b.stats())
def analisis():
    a = User(); second("analysis-worker", 8089, "/health"); ids = []
    for i in range(8):
        g = mk_local(a, "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6".split()); a.mob("POST", f"/games/{g['gameId']}/resign", json={"side": "white"}); ids.append(a.web("POST", "/tutor/analyses", json={"gameId": g["gameId"], "language": "es", "detailLevel": "brief", "depth": 12}).json()["analysisId"])
    q = "db.analyses.find({analysisId:{$in:%s}},{_id:0,status:1,claimCount:1}).toArray()" % json.dumps(ids); ok, t = wait(lambda: all(x["status"] == "completed" for x in mongo(q, "mongo-analysis-db")), 180, 2); r = mongo(q, "mongo-analysis-db"); check("analysis-worker ×2: 8 análisis completados, cada uno tomado una vez", ok and all(x["claimCount"] == 1 for x in r), (f"{t}s", [x["claimCount"] for x in r]))
    n = [sum(i in (lambda p: p[1] + p[2])(sh("docker", "logs", "--since", "5m", c)) for i in ids) for c in ("analysis-worker", "f1x-analysis-worker")]; info("análisis mencionados en el log de cada worker", n)
def tutor():
    a = User(); B = second("tutor-component", 8085, "/health"); g = mk_local(a, ["e2e4", "e7e5"]); a.mob("POST", f"/games/{g['gameId']}/resign", json={"side": "white"})
    async def run():
        async with httpx.AsyncClient(timeout=30, headers={"X-User-Id": a.id}) as c: return await asyncio.gather(*(c.post(f"http://{h}/internal/tutor/analyses", json={"gameId": g["gameId"], "language": "es", "detailLevel": "brief", "depth": 8, "game": {"status": "finished", "endReason": "surrender", "moveCount": 2, "participantIds": [a.id]}}) for h in ("10.20.3.16:8085", B) * 8))
    rs = asyncio.run(run()); n = mongo(f"db.analyses.countDocuments({{gameId:'{g['gameId']}'}})", "mongo-analysis-db"); check("tutor ×2: 16 solicitudes simultáneas iguales → 1 análisis", n == 1 and all(r.status_code in (200, 202) for r in rs), (n, sorted({r.status_code for r in rs}), rs[0].text[:120]))
def botcito():
    for c, p, path, body in (("botcito-component", 8086, "/internal/engine/best-move", {"fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", "botLevel": 20}),):
        B = second(c, p, "/health"); rs = [httpx.post(f"http://{h}{path}", json=body, timeout=30) for h in (f"10.20.3.17:{p}", B) * 5]; info("respuestas", (rs[0].status_code, rs[0].text[:120])); check("botcito ×2: cualquiera de las dos atiende cualquier petición", all(r.status_code == 200 for r in rs)); drop(c)

EXP = dict(mp_reparto=(mp_reparto, ["multiplayer-component"]), mp_arranque=(mp_arranque, ["multiplayer-component"]), mp_reconexion=(mp_reconexion, ["multiplayer-component"]), sp_reparto=(sp_reparto, ["single-player-component"]), gateway=(gateway, ["api-gateway-component"]), auth_profile=(auth_profile, ["auth-component", "profile-stats-component"]), timeouts=(timeouts, ["timeout-worker"]), analisis=(analisis, ["analysis-worker"]), tutor=(tutor, ["tutor-component"]), botcito=(botcito, ["botcito-component"]))
if __name__ == "__main__":
    out = Path(sys.argv[1])
    for n in sys.argv[2:] or EXP:
        f.group = "escala:" + n; log("=== " + f.group); fn, cs = EXP[n]
        try: fn()
        except Exception as e: check("el experimento terminó sin excepción del arnés", False, f"{type(e).__name__}: {e}"); traceback.print_exc()
        finally:
            for c in cs: drop(c)
        prev = json.loads(out.read_text()) if out.exists() else []; out.write_text(json.dumps(prev + [r for r in f.results if r["grupo"] == f.group], ensure_ascii=False, indent=1))
