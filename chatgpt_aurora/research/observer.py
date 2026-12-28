"""Public-data observer with isolated, durable forward paper books."""
import time,json
from concurrent.futures import ThreadPoolExecutor
import forward

def run(stop, emit=print, path=None):
    if path is None:
        # Backward-compatible observation-only callers.
        while not stop():
            tick=time.time()
            try:
                o=forward.collect()
                if not forward.valid(o): raise ValueError("stale/invalid")
                if not stop(): emit("AURORA_RESEARCH_OBS "+json.dumps(o,separators=(",",":"),allow_nan=False),flush=True)
            except Exception as e:
                if not stop(): emit("AURORA_RESEARCH_ERROR "+type(e).__name__+": "+str(e)[:180],flush=True)
            time.sleep(max(1,30-(time.time()-tick)))
        return
    import autonomous
    books=autonomous.Books(path); okx=autonomous.OKX()
    last_report=0; save_pending=False
    with ThreadPoolExecutor(max_workers=2) as pool:
        while not stop():
            tick=time.time()
            if save_pending:
                try: books.save();save_pending=False
                except Exception as e:
                    emit("AURORA_RESEARCH_STORAGE_ERROR "+type(e).__name__+": "+str(e)[:180],flush=True)
                    time.sleep(30);continue
            jobs={source:pool.submit(collect) for source,collect in
                  (("binance",forward.collect),("okx",okx.collect)) if books.can_poll(source,tick)}
            for source,future in jobs.items():
                if stop(): return
                try:
                    o=future.result();o["source"]=source
                    books.sample(source,o)
                    if source=="binance":
                        emit("AURORA_RESEARCH_OBS "+json.dumps(o,separators=(",",":"),allow_nan=False),flush=True)
                except Exception as e:
                    books.failure(source,e)
                    emit("AURORA_RESEARCH_ERROR "+source+" "+type(e).__name__+": "+str(e)[:180],flush=True)
            if stop(): return
            try: books.save()
            except Exception as e:
                save_pending=True
                emit("AURORA_RESEARCH_STORAGE_ERROR "+type(e).__name__+": "+str(e)[:180],flush=True)
                time.sleep(30);continue
            for r in books.state["books"]:
                if r["events"] and r["events"][-1]["t"]>=tick:
                    emit("AURORA_FUTURES_EVENT "+json.dumps(dict(source=r["source"],strategy=r["kind"],leverage=r["lev"],event=r["events"][-1]),separators=(",",":"),allow_nan=False),flush=True)
            if tick-last_report>=60:
                emit("AURORA_FUTURES_CHECK "+json.dumps(books.report(),separators=(",",":"),allow_nan=False),flush=True)
                last_report=tick
            time.sleep(max(1,30-(time.time()-tick)))
