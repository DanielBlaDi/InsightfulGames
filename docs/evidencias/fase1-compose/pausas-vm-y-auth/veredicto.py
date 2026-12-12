import json, sys, csv
d='/tmp/claude-1000/s/398507512293/scratchpad'
P=[json.loads(l) for l in open(d+'/pausas.jsonl')]; R=list(csv.DictReader(open(d+'/recursos.csv')))
def q(v,p): v=sorted(v); return v[min(len(v)-1,int(p*len(v)))] if v else None
for f in sys.argv[1:]:
    r=json.load(open(f)); sol=lambda a,b:[p for p in P if p['ini']<b and p['fin']>a]
    ps=sol(r['ini'],r['fin']); mal=[]
    for s in r['pasos']:
        if not s['ok']: s['causa']='PAUSA DE VM' if sol(s['ini'],s['fin']) else 'SIN PAUSA: aplicación/prueba'; mal.append(s)
    ver='INTERRUMPIDO (no aprobado)' if ps else 'FALLO' if mal or r['abortado'] else 'APROBADO'
    print(f"\n### {f.split('/')[-1]}: {ver} | {r['fin']-r['ini']:.1f}s | pasos ok {sum(s['ok'] for s in r['pasos'])}/{len(r['pasos'])} | pausas {len(ps)} (max {max([p['hueco_mono_s'] for p in ps],default=0)}s) | {r['abortado'] or ''}")
    for s in mal: print('  X',s['paso'],s['ms'],'ms',s['clase'],s['det'],'=>',s['causa'])
    print('  más lentos:',', '.join(f"{s['paso']} {s['ms']}ms" for s in sorted(r['pasos'],key=lambda s:-s['ms'])[:6]))
    for n in('web','movil'):
        v=[x for x in r['sondas'] if x[0]==n]; l=[x[3] for x in v if not sol(x[1],x[2])]
        print(f"  sonda {n}: n={len(v)} errores={sum(x[4]!=200 for x in v)} p50={q(l,.5)} p95={q(l,.95)} max={max(l,default=None)} ms (fuera de pausas)")
    m=[x for x in R if r['ini']<=float(x['epoch'])<=r['fin']+1]; c=lambda k:[float(x[k]) for x in m]
    if m: print(f"  CPU media {sum(c('cpu_pct'))/len(m):.0f}% max {max(c('cpu_pct')):.0f}% | steal max {max(c('steal_pct'))}% | iowait max {max(c('iowait_pct'))}% | RAM disp. min {min(c('ram_disp_mb')):.0f} MB | swap max {max(c('swap_mb')):.0f} MB | swapin/out {sum(c('swapin')):.0f}/{sum(c('swapout')):.0f} | psi_mem {sum(c('psi_mem_ms')):.0f} ms | psi_io {sum(c('psi_io_ms')):.0f} ms")
