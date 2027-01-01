"""Read-only non-scored Digital X/Upbit public executable-depth comparison."""
import json,time,urllib.request,urllib.error
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from datetime import datetime,timezone
from hashlib import sha256
from pathlib import Path
ROOT=Path("digitalx_probe_evidence");ROOT.mkdir(exist_ok=True)
SYMS=["BTC","ETH","SOL","XRP","DOGE","USDT"]
COST={"DigitalX":D(".0005"),"Upbit":D(".001")}
def get(venue,sym):
    if venue=="DigitalX":url="https://api.digitalx.miraeasset.com/v2/orderbook?symbol="+sym.lower()+"_krw"
    else:url="https://api.upbit.com/v1/orderbook?markets=KRW-"+sym
    start=time.time()
    try:
        with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"MAGI-AURORA-PublicDataProbe/1.0","Accept":"application/json"}),timeout=5) as r:
            raw=r.read(524288);status=r.status
        end=time.time();x=json.loads(raw)
        h=sha256(raw).hexdigest();(ROOT/(h+".json")).write_bytes(raw)
        if venue=="DigitalX":
            assert x["success"] is True;v=x["data"];ts=v["timestamp"]/1000
            asks=[(D(y["price"]),D(y["qty"])) for y in v["asks"]];bids=[(D(y["price"]),D(y["qty"])) for y in v["bids"]]
        else:
            v=x[0];ts=v["timestamp"]/1000
            asks=[(D(str(y["ask_price"])),D(str(y["ask_size"]))) for y in v["orderbook_units"]]
            bids=[(D(str(y["bid_price"])),D(str(y["bid_size"]))) for y in v["orderbook_units"]]
        assert status==200 and asks and bids and asks[0][0]>=bids[0][0] and 0<=end-ts<=5
        return dict(venue=venue,sym=sym,url=url,requested=start,received=end,source=ts,hash=h,asks=asks,bids=bids)
    except Exception as e:return dict(venue=venue,sym=sym,url=url,error=type(e).__name__+":"+str(e))
def buy(levels,krw):
    rem=krw;qty=D(0)
    for p,q in levels:
        v=min(rem,p*q*D(".10"));qty+=v/p;rem-=v
        if rem<=0:break
    return qty if rem<=0 else None
def sell(levels,qty):
    rem=qty;gross=D(0)
    for p,q in levels:
        n=min(rem,q*D(".10"));gross+=n*p;rem-=n
        if rem<=0:break
    return gross if rem<=0 else None
def metric(a):
    if "error" in a:return a
    ask,bid=a["asks"][0][0],a["bids"][0][0];fee=COST[a["venue"]]
    caps={}
    for k in (100000,500000,1000000):
        qty=buy(a["asks"],D(k)/(1+fee))
        v=sell(a["bids"],qty) if qty else None
        caps[str(k)]=None if v is None else float((1-v*(1-fee)/D(k))*100)
    return dict(venue=a["venue"],sym=a["sym"],received=a["received"],age_ms=round((a["received"]-a["source"])*1000,2),lat_ms=round((a["received"]-a["requested"])*1000,2),hash=a["hash"],spread_pct=float((ask-bid)/ask*100),top_ask_depth_10pct_krw=float(ask*a["asks"][0][1]*D(".1")),top_bid_depth_10pct_krw=float(bid*a["bids"][0][1]*D(".1")),roundtrip_loss_pct=caps)
def cross(a,b):
    if "error" in a or "error" in b or abs(a["received"]-b["received"])>2:return None
    q=buy(a["asks"],D(100000)/(1+COST[a["venue"]]))
    v=sell(b["bids"],q) if q else None
    return None if v is None else float((v*(1-COST[b["venue"]])/D(100000)-1)*100)
for i in range(5):
    for sym in SYMS:
        with ThreadPoolExecutor(max_workers=2) as ex:
            f=ex.submit(get,"DigitalX",sym);g=ex.submit(get,"Upbit",sym);a,b=f.result(),g.result()
        x=dict(scan=i,at=datetime.now(timezone.utc).isoformat(),sym=sym,digitalx=metric(a),upbit=metric(b),cross_DX_to_Upbit_100k_pct=cross(a,b),cross_Upbit_to_DX_100k_pct=cross(b,a),note="Cross metrics assume existing separate inventory; no transfer or fill.")
        print("DX_PROBE "+json.dumps(x,ensure_ascii=False),flush=True)
        with (ROOT/"observations.jsonl").open("a") as f:f.write(json.dumps(x,ensure_ascii=False)+"\n")
        time.sleep(.5)
    time.sleep(2)
