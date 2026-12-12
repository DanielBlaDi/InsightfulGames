import asyncio, json, ssl, sys, time, uuid, httpx, websockets
tipo, salida = sys.argv[1], sys.argv[2]
W, M = "https://localhost:8443", "https://localhost:8444"
tls = ssl.create_default_context(cafile="/cli/edge.crt")
UA = {"User-Agent": "Mozilla/5.0 recorrido-recuperacion"}
pasos, sondas, CTAS = [], [], []
PW = "Recorrido-" + uuid.uuid4().hex[:10]

async def paso(nombre, coro, ok=lambda r: True):
    t = time.time(); m = time.monotonic(); r = None
    try:
        r = await coro; bien = bool(ok(r)); det = "" if bien else f"inesperado: {getattr(r,'status_code','')} {getattr(r,'text',str(r))[:300]}"; cls = "" if bien else "RESPUESTA"
    except (httpx.TimeoutException, asyncio.TimeoutError) as e: bien, det, cls = False, f"{type(e).__name__}", "TIMEOUT"
    except Exception as e: bien, det, cls = False, f"{type(e).__name__}: {str(e)[:300]}", "EXCEPCION"
    pasos.append(dict(paso=nombre, ok=bien, ms=round((time.monotonic()-m)*1000), ini=t, fin=time.time(), clase=cls, det=det))
    if not bien: raise RuntimeError(nombre)
    return r
def st(*c): return lambda r: r.status_code in c
def cli(base): return httpx.AsyncClient(base_url=base, verify=tls, timeout=20, headers=UA)

async def sonda(parar):
    async with cli(W) as w, cli(M) as m:
        while not parar.is_set():
            for n, c, u in (("web", w, "/api/health"), ("movil", m, "/health")):
                t = time.time(); k = time.monotonic()
                try: s = (await c.get(u)).status_code
                except Exception as e: s = type(e).__name__
                sondas.append([n, t, time.time(), round((time.monotonic()-k)*1000), s])
            try: await asyncio.wait_for(parar.wait(), 1)
            except asyncio.TimeoutError: pass

async def alta(c, pre, nom):
    u = "rec" + uuid.uuid4().hex[:10]
    await paso(f"registro {nom}", c.post(pre+"/auth/register", json={"username": u, "password": PW}), st(201))
    r = await paso(f"login {nom}", c.post(pre+"/auth/login", json={"username": u, "password": PW}), st(200))
    ck = r.cookies.get("session") or c.cookies.get("session")
    CTAS.append((W, "/api/auth/account", {"Cookie": f"session={ck}"}) if pre else (M, "/auth/account", {"Authorization": "Bearer " + r.json()["accessToken"]}))
    return r
async def perfil(c, pre, **k):
    async def f():
        fin = time.monotonic() + 30
        while True:
            r = await c.get(pre+"/profile/me", **k)
            if r.status_code == 200 or time.monotonic() > fin: return r
            await asyncio.sleep(1)
    await paso("perfil creado por evento (RabbitMQ)", f(), st(200))
async def ws_abrir(c, ruta):
    ck = "; ".join(f"{k}={v}" for k, v in c.cookies.items())
    return await websockets.connect("wss://localhost:8443/api/ws/"+ruta, ssl=tls, origin=W, user_agent_header=UA["User-Agent"], extra_headers={"Cookie": ck}, open_timeout=20)
async def hasta(ws, cond, t=30):
    async def f():
        while True:
            m = json.loads(await ws.recv())
            if m.get("type") in ("error", "move_rejected"): raise RuntimeError(json.dumps(m))
            if cond(m): return m
    return await asyncio.wait_for(f(), t)
def est(n): return lambda m: m.get("type") == "state" and len(m["state"].get("moves", [])) >= n
async def jugar(ws, uci, v, n, t=30):
    await ws.send(json.dumps({"type": "move", "uci": uci, "expectedVersion": v}))
    return (await hasta(ws, est(n), t))["state"]

async def web():
    async with cli(W) as a, cli(W) as b:
        await paso("frontend /", a.get("/", follow_redirects=True), st(200))
        await paso("frontend /login", a.get("/login", follow_redirects=True), st(200))
        await paso("sin sesión -> 401", a.get("/api/games"), st(401))
        await alta(a, "/api", "A"); await alta(b, "/api", "B")
        await perfil(a, "/api")
        # local
        g = (await paso("local: crear", a.post("/api/games", json={"mode": "local", "timeControl": None, "visibility": "private"}), st(201))).json()
        ws = await paso("local: abrir WS", ws_abrir(a, f"games/{g['gameId']}"))
        s = g
        for i, u in enumerate(("f2f3", "e7e5", "g2g4", "d8h4")):
            s = await paso(f"local: jugada {u}", jugar(ws, u, s["version"], i+1))
        await ws.close()
        await paso("local: mate, ganan negras", a.get(f"/api/games/{g['gameId']}"), lambda r: r.status_code == 200 and r.json()["status"] == "finished" and r.json()["result"] == "black")
        # bot
        v = (await paso("bot: crear", a.post("/api/games", json={"mode": "vs_bot", "botLevel": 3, "playerColor": "white", "timeControl": None}), st(201))).json()
        ws = await paso("bot: abrir WS", ws_abrir(a, f"games/{v['gameId']}"))
        s = await paso("bot: jugar e2e4 y respuesta de Botcito", jugar(ws, "e2e4", v["version"], 2, 40))
        await ws.close()
        await paso("bot: rendirse", a.post(f"/api/games/{v['gameId']}/resign", json={}), lambda r: r.status_code == 200 and r.json()["status"] == "finished")
        # multijugador
        key = uuid.uuid4().hex; body = {"timeControl": {"minutes": 10}, "visibility": "private", "creatorColor": "white"}
        p = (await paso("multi: crear", a.post("/api/matches", json=body, headers={"Idempotency-Key": key}), st(201))).json(); mid = p["matchId"]
        await paso("multi: repetir creación (idempotente)", a.post("/api/matches", json=body, headers={"Idempotency-Key": key}), lambda r: r.json().get("matchId") == mid)
        s = (await paso("multi: unirse B", b.post(f"/api/matches/{mid}/join"), st(200))).json()
        wa = await paso("multi: WS A", ws_abrir(a, f"matches/{mid}")); wb = await paso("multi: WS B", ws_abrir(b, f"matches/{mid}"))
        s = (await paso("multi: estado actual", a.get(f"/api/matches/{mid}"), lambda r: r.status_code == 200 and r.json()["status"] == "in_progress")).json()
        async def mv(x, y, u, n):
            r, _ = await asyncio.gather(jugar(x, u, s["version"], n), hasta(y, est(n))); return r
        s = await paso("multi: A e2e4, B la recibe", mv(wa, wb, "e2e4", 1))
        s = await paso("multi: B e7e5, A la recibe", mv(wb, wa, "e7e5", 2))
        await paso("multi: B se rinde", b.post(f"/api/matches/{mid}/resign"), st(200))
        await paso("multi: A recibe game_over", hasta(wa, lambda m: m.get("type") == "game_over"), lambda m: m["result"] == "white")
        await wa.close(); await wb.close()
        async def stats():
            fin = time.monotonic() + 30
            while True:
                r = await a.get("/api/stats/me")
                if r.status_code != 200 or r.json().get("gamesPlayed", 0) >= 1 or time.monotonic() > fin: return r
                await asyncio.sleep(1)
        await paso("estadísticas tras la victoria", stats(), lambda r: r.status_code == 200 and r.json()["wins"] >= 1)
        await paso("historial con 3 partidas", a.get("/api/games?limit=20"), lambda r: r.status_code == 200 and len(r.json()["items"]) == 3)
        an = (await paso("tutor: pedir análisis", a.post("/api/tutor/analyses", json={"gameId": g["gameId"]}), st(200, 201, 202))).json()
        aid = an.get("analysisId") or an.get("id")
        async def fin_an():
            fin = time.monotonic() + 180
            while True:
                r = await a.get(f"/api/tutor/analyses/{aid}")
                if r.status_code != 200 or r.json().get("status") in ("completed", "failed", "done") or time.monotonic() > fin: return r
                await asyncio.sleep(1)
        await paso("tutor: análisis terminado", fin_an(), lambda r: r.status_code == 200 and r.json()["status"] in ("completed", "done"))
        await paso("tutor: resultado", a.get(f"/api/tutor/analyses/{aid}/result"), st(200))
        await paso("borrar cuenta A", a.delete("/api/auth/account"), st(204)); await paso("borrar cuenta B", b.delete("/api/auth/account"), st(204))

async def movil():
    async with cli(M) as c:
        await paso("sin token -> 401", c.get("/home"), st(401))
        t = (await alta(c, "", "app")).json()["accessToken"]; h = {"Authorization": "Bearer " + t}
        await perfil(c, "", headers=h)
        await paso("home sin servicios caídos", c.get("/home", headers=h), lambda r: r.status_code == 200 and not r.json()["unavailable"])
        await paso("estadísticas", c.get("/stats/me", headers=h), st(200))
        g = (await paso("local: crear", c.post("/games", json={"mode": "local", "timeControl": None}, headers=h), st(201))).json(); u = f"/games/{g['gameId']}"; v = g["version"]
        s = (await paso("local: e2e4", c.post(u+"/moves", json={"uci": "e2e4", "expectedVersion": v}, headers=h), st(200))).json()
        await paso("local: versión vieja -> 409", c.post(u+"/moves", json={"uci": "e7e5", "expectedVersion": v}, headers=h), st(409))
        await paso("local: e7e5", c.post(u+"/moves", json={"uci": "e7e5", "expectedVersion": s["version"]}, headers=h), st(200))
        await paso("local: rendirse blancas", c.post(u+"/resign", json={"side": "white"}, headers=h), lambda r: r.status_code == 200 and r.json()["result"] == "black")
        await paso("detalle", c.get(u, headers=h), st(200))
        await paso("historial", c.get("/games?limit=20", headers=h), lambda r: r.status_code == 200 and len(r.json()["items"]) == 1)
        await paso("/internal bloqueado", c.get("/internal/auth/login"), st(403, 404))
        await paso("borrar cuenta", c.delete("/auth/account", headers=h), st(204))

async def main():
    parar = asyncio.Event(); s = asyncio.create_task(sonda(parar)); t = time.time(); err = None
    try: await {"web": web, "movil": movil}[tipo]()
    except Exception as e: err = f"{type(e).__name__}: {e}"
    if err:
        for c, ruta, h in CTAS:
            try:
                async with cli(c) as x: await x.delete(ruta, headers=h)
            except Exception: pass
    parar.set(); await s
    json.dump(dict(tipo=tipo, ini=t, fin=time.time(), abortado=err, pasos=pasos, sondas=sondas), open("/out/"+salida, "w"), ensure_ascii=False)
asyncio.run(main())
