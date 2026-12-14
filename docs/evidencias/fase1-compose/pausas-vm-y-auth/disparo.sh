S=/tmp/claude-1000/s/398507512293/scratchpad; rm -f $S/cpu?.log
for c in 0 1 2 3; do python3 $S/porcpu.py $c 900 & done
f(){ echo "$(date +%s.%N) $1" >> $S/fases.txt; }; : > $S/fases.txt
f reposo; sleep 200
f sin_red; for i in $(seq 30); do f "arranque sin_red"; docker run --rm --network none --entrypoint true api-gateway-component:dev; sleep 2; done
f reposo2; sleep 60
f con_red; for i in $(seq 30); do f "arranque con_red"; docker run --rm --entrypoint true api-gateway-component:dev; sleep 2; done
f fin; pkill -P $$ python3; echo listo
