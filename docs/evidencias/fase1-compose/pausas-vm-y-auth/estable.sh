# espera N s seguidos sin pausas nuevas (máx 8 min)
S=/tmp/claude-1000/s/398507512293/scratchpad
for i in $(seq 240); do r=$(python3 -c "
import json,time
u=[json.loads(l)['fin'] for l in open('$S/pausas.jsonl')]
b=float(open('/proc/uptime').read().split()[0])
print(int(time.time()-max(u+[time.time()-b])))"); [ "$r" -ge "$1" ] && { echo "estable: ${r}s sin pausas"; exit 0; }; sleep 2; done; echo "NO ESTABLE"; exit 1
