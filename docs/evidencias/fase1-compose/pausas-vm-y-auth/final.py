import json,subprocess as sp,time,socket,urllib.request,ssl,sys
d='/tmp/claude-1000/s/398507512293/scratchpad'; L=open(d+'/final.log','a',buffering=1)
def log(*a): L.write(time.strftime('%H:%M:%S ')+' '.join(map(str,a))+'\n')
def P(): return [json.loads(l) for l in open(d+'/pausas.jsonl')]
def toca(a,b): time.sleep(.5); return [p['hueco_mono_s'] for p in P() if p['ini']<b and p['fin']>a]
def estable(n=60,lim=600):
    f=time.monotonic()+lim
    while time.monotonic()<f:
        time.sleep(1)
        if time.time()-max([p['fin'] for p in P()]+[0])>=n: return True
    return False
def sh(*a): return sp.run(a,capture_output=True,text=True).stdout.strip()
def http(u,t,data=None):
    k=time.monotonic(); c=ssl.create_default_context(cafile=d+'/cli/edge.crt') if u.startswith('https') else None
    try: r=urllib.request.urlopen(urllib.request.Request(u,data,{'Content-Type':'application/json','User-Agent':'Mozilla/5.0 recuperacion'}),timeout=t,context=c); s=r.status
    except urllib.error.HTTPError as e: s=e.code
    except Exception as e: s=type(e).__name__
    return s,round(time.monotonic()-k,2)
ready=lambda t=3: http('http://10.20.3.12:8081/ready',t)
login=lambda: http('https://localhost:8443/api/auth/login',60,b'{"username":"noexiste123","password":"clave-segura-123"}')
def mysql():
    try:
        s=socket.create_connection(('10.20.3.25',3306),1); s.settimeout(1); x=s.recv(5); s.close(); return len(x)==5 and x[4]==10
    except OSError: return False
def hasta(f,lim=150):
    k=time.monotonic()
    while time.monotonic()-k<lim:
        if f(): return round(time.monotonic()-k,1)
        time.sleep(.2)
insp=lambda: sh('docker','inspect','-f','{{.RestartCount}} {{.State.Status}} exit={{.State.ExitCode}} {{.State.StartedAt}}','auth-component')
def sanos(): hasta(lambda: ready()[0]==200); hasta(lambda: 'healthy' == sh('docker','inspect','-f','{{.State.Health.Status}}','auth-component'))
def A():
    sh('docker','stop','auth-component','mysql-db'); e=[]; sh('docker','start','auth-component'); k=time.monotonic(); ant=''
    while time.monotonic()-k<25:
        x=insp().rsplit(' ',1)[0]
        if x!=ant: e.append(f'{time.monotonic()-k:.1f}s:{x}')
        ant=x; time.sleep(.2)
    sh('docker','start','mysql-db'); m=hasta(mysql); r=hasta(lambda: ready()[0]==200)
    return dict(estados=e,mysql_listo_s=m,auth_ready_tras_mysql_s=r,reinicios=insp().split()[0],login=login())
def B():
    i=insp(); sh('docker','stop','mysql-db'); l=login(); rd=ready(40); sh('docker','start','mysql-db'); m=hasta(mysql); r=hasta(lambda: ready()[0]==200)
    return dict(login_caida=l,ready_caida=rd,mysql_listo_s=m,auth_ready_tras_mysql_s=r,mismo_proceso=insp()==i,login=login())
def recorridos(fase,n=2):
    ok=0
    for k in range(6):
        if ok==n: return
        if not estable(): log(fase,'SIN VENTANA ESTABLE'); return
        a=time.time(); q=[]
        for t in('web','movil'):
            sp.run(['docker','exec','recorrido-cli','python','/cli/recorrido.py',t,f'{fase}_{k}_{t}.json'])
        b=time.time(); z=toca(a,b)
        for t in('web','movil'):
            r=json.load(open(f'{d}/out2/{fase}_{k}_{t}.json')); q.append(not r['abortado']); log(fase,k,t,f"{sum(s['ok'] for s in r['pasos'])}/{len(r['pasos'])}",f"{r['fin']-r['ini']:.1f}s",r['abortado'] or 'sin errores','PAUSAS' if z else 'limpio',z)
        ok+= (not z) and all(q)
sh('docker','run','-d','--name','recorrido-cli','--network','host','--user','10001','-v',d+'/cli:/cli:ro','-v',d+'/out2:/out','--entrypoint','sleep','api-gateway-component:dev','3600')
try:
    sanos(); recorridos('antes')
    for nom,f in(('A_auth_sin_mysql',A),('B_mysql_cae',B)):
        for k in range(6):
            if not estable(): log(nom,'SIN VENTANA ESTABLE'); break
            a=time.time(); r=f(); z=toca(a,time.time()); log(nom,k,'INTERRUMPIDA' if z else 'LIMPIA',z,json.dumps(r)); sanos()
            if not z: break
    recorridos('despues')
finally:
    sh('docker','start','mysql-db','auth-component'); sh('docker','rm','-f','recorrido-cli'); log('FIN')
