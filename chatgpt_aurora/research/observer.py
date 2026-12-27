"""Passive public-data observer. No arena state, position, collateral or order access."""
import time,json
import forward
def run(stop, emit=print):
    start=time.time()
    while not stop() and time.time()-start<86400+120:
        tick=time.time()
        try:
            o=forward.collect()
            if not forward.valid(o): raise ValueError("stale/invalid")
            if not stop(): emit("AURORA_RESEARCH_OBS "+json.dumps(o,separators=(",",":"),allow_nan=False),flush=True)
        except Exception as e:
            if not stop(): emit("AURORA_RESEARCH_ERROR "+type(e).__name__+": "+str(e)[:180],flush=True)
        time.sleep(max(1,30-(time.time()-tick)))
