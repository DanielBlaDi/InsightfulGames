"""Testigo: late cada 100 ms. Un hueco grande = el proceso no corrió (pausa de VM o falta de CPU).
pausas.jsonl: huecos >=500 ms. recursos.csv: muestra cada 1 s."""
import time, json, os, sys
d=sys.argv[1]
P=open(d+'/pausas.jsonl','a',buffering=1); R=open(d+'/recursos.csv','a',buffering=1)
def cpu():
    v=list(map(int,open('/proc/stat').readline().split()[1:9])); return v
def mem():
    m={l.split(':')[0]:int(l.split()[1]) for l in open('/proc/meminfo')}
    return m['MemAvailable']//1024,(m['SwapTotal']-m['SwapFree'])//1024
def psi(k):
    return [int(l.rsplit('=',1)[1]) for l in open('/proc/pressure/'+k)]
def swp():
    v=dict(l.split() for l in open('/proc/vmstat')); return int(v['pswpin']),int(v['pswpout']),int(v['pgmajfault'])
def snap(): return dict(cpu=cpu(),psi_cpu=psi('cpu')[0],psi_io=psi('io')[0],psi_mem=psi('memory')[0],sw=swp())
if os.path.getsize(d+'/recursos.csv')==0:
    R.write('epoch,hora,cpu_pct,iowait_pct,steal_pct,ram_disp_mb,swap_mb,swapin,swapout,majfault,psi_cpu_ms,psi_io_ms,psi_mem_ms,load1\n')
prev=snap(); tm=time.monotonic(); tw=time.time(); last=tm
while True:
    time.sleep(0.1)
    m=time.monotonic(); w=time.time(); gap=m-tm; wg=w-tw
    if gap>0.5 or abs(wg-gap)>0.5:
        s=snap(); dc=[a-b for a,b in zip(s['cpu'],prev['cpu'])]
        P.write(json.dumps(dict(ini=tw,fin=w,hora=time.strftime('%H:%M:%S',time.localtime(tw)),hueco_mono_s=round(gap,3),hueco_reloj_s=round(wg,3),
          cpu_ticks_desde_muestra=sum(dc),ticks_esperados=round((m-last)*100*os.cpu_count()),idle=dc[3],iowait=dc[4],steal=dc[7],
          psi_io_ms=(s['psi_io']-prev['psi_io'])//1000,psi_mem_ms=(s['psi_mem']-prev['psi_mem'])//1000,psi_cpu_ms=(s['psi_cpu']-prev['psi_cpu'])//1000))+'\n')
    tm,tw=m,w
    if m-last>=1:
        s=snap(); dc=[a-b for a,b in zip(s['cpu'],prev['cpu'])]; t=sum(dc) or 1; a,sw=mem()
        R.write(','.join(map(str,[round(w,2),time.strftime('%H:%M:%S'),round(100*(t-dc[3]-dc[4])/t,1),round(100*dc[4]/t,1),round(100*dc[7]/t,1),a,sw,
          *[x-y for x,y in zip(s['sw'],prev['sw'])],*[(s[k]-prev[k])//1000 for k in('psi_cpu','psi_io','psi_mem')],open('/proc/loadavg').read().split()[0]]))+'\n')
        prev=s; last=m
