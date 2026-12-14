import time,datetime
last=time.monotonic(); lw=time.time()
while True:
    time.sleep(0.5)
    n=time.monotonic(); w=time.time(); gap=max(n-last,w-lw)
    if gap>2: print(datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),f"pausa {gap-0.5:.1f}s",flush=True)
    last=n; lw=w
