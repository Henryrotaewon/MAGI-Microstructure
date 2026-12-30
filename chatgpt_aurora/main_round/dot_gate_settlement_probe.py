"""Public-only Gate ticker capture bracketing funding; never infer settlement.
A mark ticker is a recent mark, not the exchange's private position settlement.
No private endpoint, position, order, funding payment or product admission.
"""
import argparse,asyncio,json,hashlib,time
from pathlib import Path
from datetime import datetime,timezone
from readiness_v2 import canonical
from dot_gate_public_probe import capture,verify
from dot_gate_funding_audit import rate_evidence
URL="wss://fx-ws.gateio.ws/v4/ws/usdt"
DOC="https://www.gate.com/docs/developers/futures/ws/en/#tickers-notification"
def now():return datetime.now(timezone.utc)
def assess(records,settled_s):
    marks=[];contextual=[]
    for row in records:
        raw=row["raw"];assert hashlib.sha256(raw.encode()).hexdigest()==row["sha256"]
        msg=json.loads(raw)
        if msg.get("channel")!="futures.tickers" or msg.get("event")!="update":continue
        for t in msg["result"]:
            if t.get("contract")!="BTC_USDT" or t.get("event_type")=="snapshot":continue
            if "t_us" not in t or "mark_price" not in t:continue
            evidence=dict(exchange_mark_ticker_us=int(t["t_us"]),mark=t["mark_price"],received=row["received"],sha256=row["sha256"],price_type=t.get("price_type"))
            contextual.append(evidence)
            if t.get("price_type")=="mark":marks.append(evidence)
    target=settled_s*1000000 if settled_s else None
    exact=[m for m in marks if m["exchange_mark_ticker_us"]==target]
    before=[m for m in marks if target is not None and m["exchange_mark_ticker_us"]<target]
    after=[m for m in marks if target is not None and m["exchange_mark_ticker_us"]>target]
    # Even timestamp-equal tickers are not documented as the funding settlement mark.
    return dict(ticker_mark_updates=len(marks),recent_mark_context_updates=len(contextual),exact_timestamp_tickers=exact,
      nearest_before=max(before,key=lambda m:m["exchange_mark_ticker_us"]) if before else None,
      nearest_after=min(after,key=lambda m:m["exchange_mark_ticker_us"]) if after else None,
      settlement_mark=None,funding_payment=None,score_eligible=False,venue_admitted=False,
      interpretation="ticker generation time and recent mark; not a documented settlement mark")
async def stream(root,start,end):
    import websockets
    records=[];status="OK";root=Path(root);root.mkdir(exist_ok=False)
    while time.time()<start:await asyncio.sleep(min(.2,max(0,start-time.time())))
    request=dict(time=int(time.time()),channel="futures.tickers",event="subscribe",payload=["BTC_USDT"])
    (root/"request.json").write_text(canonical(dict(url=URL,doc=DOC,sent=now(),payload=request,header={"timeUnit":"microsecond"}))+"\n")
    try:
        async with websockets.connect(URL,additional_headers={"timeUnit":"microsecond"},open_timeout=6,close_timeout=2,max_size=512*1024) as ws:
            await ws.send(json.dumps(request))
            while time.time()<end:
                try:raw=await asyncio.wait_for(ws.recv(),timeout=min(3,max(.05,end-time.time())))
                except asyncio.TimeoutError:continue
                if isinstance(raw,bytes):raw=raw.decode()
                record=dict(raw=raw,received=now().isoformat(),sha256=hashlib.sha256(raw.encode()).hexdigest())
                records.append(record)
                with (root/"stream.jsonl").open("a") as f:f.write(canonical(record)+"\n");f.flush()
    except Exception as exc:status=type(exc).__name__+": "+str(exc)[:250]
    return records,status
def run(root,start,end,settled_s):
    root=Path(root);records,status=asyncio.run(stream(root,start,end))
    result=dict(assess(records,settled_s),stream_status=status,frames=len(records),settled_s=settled_s)
    if settled_s is not None and time.time()>=settled_s:
        for i in range(5):
            f=json.loads(canonical(capture("funding")));(root/f"funding_{i}.json").write_text(canonical(f)+"\n")
            try:
                r=rate_evidence(f)
                if r["settled_s"]==settled_s:result["realized_rate"]=r;break
            except Exception:pass
            if f["status"] in (0,401,403,429,451):break
            time.sleep(3)
    (root/"result.json").write_text(canonical(result)+"\n");return result
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--settled-s",type=int);p.add_argument("--duration",type=int,default=15)
    a=p.parse_args();start=time.time() if a.settled_s is None else a.settled_s-15
    end=start+a.duration if a.settled_s is None else a.settled_s+20
    print(canonical(run(a.root,start,end,a.settled_s)))
