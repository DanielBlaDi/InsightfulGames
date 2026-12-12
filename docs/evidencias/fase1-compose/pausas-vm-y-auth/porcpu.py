import os,sys,time
c=int(sys.argv[1]); os.sched_setaffinity(0,{c}); f=open(f'/tmp/claude-1000/s/398507512293/scratchpad/cpu{c}.log','a',buffering=1); t=time.monotonic(); fin=t+float(sys.argv[2])
while t<fin:
    time.sleep(.1); m=time.monotonic()
    if m-t>.5: w=time.time(); f.write(f'{w-(m-t):.2f} {w:.2f} {m-t:.2f}\n')
    t=m
