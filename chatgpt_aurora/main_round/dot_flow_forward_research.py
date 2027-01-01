"""Non-scored forward microstructure experiment, market data only.
Large public trades are a proxy, not evidence of wallet or whale identity.
No actual order, no guaranteed edge, no strategy fitting on outcomes.
"""
import json,time,urllib.request,statistics,threading
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from decimal import Decimal as D,ROUND_DOWN
LOTS={}
P=Path("flow_evidence");P.mkdir(exist_ok=True)
H={"User-Agent":"MAGI-AURORA-PublicDataProbe/1.0","Accept":"application/json"}
PACER_LOCK=threading.Lock()
NEXT_REQUEST={}
def pace(url):
    if 'api.upbit.com/' not in url:return
    with PACER_LOCK:
        now=time.monotonic();slot=max(now,NEXT_REQUEST.get('upbit',now));NEXT_REQUEST['upbit']=slot+.30
    time.sleep(max(0,slot-time.monotonic()))
def get(u):
    pace(u)
    s=time.time()
    with urllib.request.urlopen(urllib.request.Request(u,headers=H),timeout=5) as r:
        if r.status!=200:raise ValueError(r.status)
        b=r.read(2000000)
    t=time.time();h=sha256(b).hexdigest();(P/(h+".json")).write_bytes(b)
    return json.loads(b),s,t,h
def log(k,o):
    text=k+" "+json.dumps(o,default=str,ensure_ascii=False);print(text,flush=True)
    with (P/"summary.jsonl").open("a") as f:f.write(text+"\n")
def d(v):return D(str(v))
def select():
    u,_,_,_=get("https://api.upbit.com/v1/ticker/all?quote_currencies=KRW")
    a=sorted([x for x in u if x["market"].startswith("KRW-") and x["market"]!="KRW-USDT"],key=lambda x:x["acc_trade_price_24h"],reverse=True)[:50]
    us=list({x["market"]:x for x in a[:6]+sorted(a,key=lambda x:abs(x["signed_change_rate"]),reverse=True)[:10]}.values())[:12]
    o,_,_,_=get("https://www.okx.com/api/v5/market/tickers?instType=SWAP")
    a=[]
    for x in o["data"]:
        try:
            if x["instId"].endswith("-USDT-SWAP") and d(x["open24h"])>0 and d(x["volCcy24h"])>0:a.append((x["instId"],d(x["last"])*d(x["volCcy24h"]),d(x["last"])/d(x["open24h"])-1))
        except Exception:pass
    a=sorted(a,key=lambda x:x[1],reverse=True)[:50];os=list({x[0]:x for x in a[:6]+sorted(a,key=lambda x:abs(x[2]),reverse=True)[:10]}.values())[:12]
    return [("upbit",x["market"],D(1)) for x in us]+[("okx",x[0],None) for x in os]
def face(m):
    x,_,_,_=get("https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId="+m);z=x["data"][0]
    assert z["state"]=="live" and z["ctType"]=="linear" and z["ctValCcy"]==m.split("-")[0] and z.get("ctMult") in ("1","")
    LOTS[m]=d(z["lotSz"])*d(z["ctVal"]);return d(z["ctVal"])
def book(v,m,f):
    if v=="upbit":
        x,s,t,h=get("https://api.upbit.com/v1/orderbook?markets="+m);z=x[0];assert z["market"]==m
        ts=z["timestamp"]/1000;asks=[(d(q["ask_price"]),d(q["ask_size"])) for q in z["orderbook_units"]];bids=[(d(q["bid_price"]),d(q["bid_size"])) for q in z["orderbook_units"]]
    else:
        x,s,t,h=get("https://www.okx.com/api/v5/market/books?instId="+m+"&sz=20");assert x["code"]=="0";z=x["data"][0]
        ts=int(z["ts"])/1000;asks=[(d(q[0]),d(q[1])*f) for q in z["asks"]];bids=[(d(q[0]),d(q[1])*f) for q in z["bids"]]
    assert asks and bids and asks[0][0]>=bids[0][0], 'empty/crossed book'
    assert 0<=t-ts<=5, f'book age {t-ts:.3f}s'
    return dict(asks=asks,bids=bids,s=s,t=t,ts=ts,hash=h)
def trades(v,m,f):
    if v=="upbit":
        x,s,t,h=get("https://api.upbit.com/v1/trades/ticks?market="+m+"&count=100")
        z=[(int(y["timestamp"])/1000,d(y["trade_price"]),d(y["trade_volume"]),1 if y["ask_bid"]=="BID" else -1,str(y["sequential_id"])) for y in x if y["market"]==m]
    else:
        x,s,t,h=get("https://www.okx.com/api/v5/market/trades?instId="+m+"&limit=100");assert x["code"]=="0"
        z=[(int(y["ts"])/1000,d(y["px"]),d(y["sz"])*f,1 if y["side"]=="buy" else -1,str(y["tradeId"])) for y in x["data"] if y["instId"]==m]
    z=sorted([x for x in z if t-30<=x[0]<=t],key=lambda x:x[0]);assert len({x[4] for x in z})==len(z)
    return z,h,t
def weigh(q):
    bid=sum(p*z for p,z in q["bids"][:5]);ask=sum(p*z for p,z in q["asks"][:5])
    return (bid-ask)/(bid+ask) if bid+ask else D(0)
def feature(v,m,f):
    try:
        with ThreadPoolExecutor(max_workers=2) as ex:
            a=ex.submit(book,v,m,f);b=ex.submit(trades,v,m,f);q=a.result();z,h,t=b.result()
        assert len(z)>=12, f'only {len(z)} trades in 30 seconds'
        assert abs(q["t"]-t)<=2, 'feature request time skew >2s'
        total=sum(p*n for _,p,n,_,_ in z);flow=sum(p*n*s for _,p,n,s,_ in z)/total
        sizes=sorted(p*n for _,p,n,_,_ in z);threshold=sizes[max(0,int(len(sizes)*.9)-1)]
        large=[p*n*s for _,p,n,s,_ in z if p*n>=threshold];lf=sum(large)/sum(abs(x) for x in large)
        momentum=(z[-1][1]/z[0][1]-1)*100;imb=weigh(q);spread=(q["asks"][0][0]/q["bids"][0][0]-1)*100
        count=lambda s:sum([s*flow>D(".20"),s*lf>D(".20"),s*imb>D(".10"),s*momentum>D(".04")])
        scores=[(count(s),s) for s in (1,-1) if v=="okx" or s==1]
        score,s=max(scores);qualified=score>=3
        return dict(v=v,m=m,f=f,book=q,trade_hash=h,observed=max(q["t"],t),trade_count=len(z),flow=flow,large_trade_proxy=lf,largest_trade_notional=max(sizes),depth_imbalance=imb,momentum_pct=momentum,spread_pct=spread,score=score,side=s,qualified=qualified)
    except Exception as e:return dict(v=v,m=m,error=type(e).__name__+":"+str(e))
def take(q,side,qty=None,budget=None):
    levels=q["asks"] if side==1 else q["bids"];filled=D(0);cash=D(0)
    for p,z in levels:
        n=z*D(".1")
        if qty is not None:n=min(n,qty-filled)
        else:n=min(n,(budget-cash)/p)
        filled+=n;cash+=p*n
        if qty is not None and filled>=qty:return filled,cash
        if budget is not None and cash>=budget-D(".00000001"):return filled,cash
    return None

# Preregistered parallel hypotheses, not chosen from historical outcomes.
# A burst follows price and signed flow; a reversal requires opposite
# depth and large-print pressure after a directional move.
def hypotheses(a):
    out=[]
    for side in (1,-1):
        if a["v"]=="upbit" and side<0:continue
        if (side*a["momentum_pct"]>=D(".12") and side*a["flow"]>=D(".35")
            and side*a["large_trade_proxy"]>=D(".20")):
            out.append(("burst",side))
        if (side*a["momentum_pct"]<=D("-.18") and side*a["depth_imbalance"]>=D(".25")
            and side*a["large_trade_proxy"]>=D(".30")):
            out.append(("reversal",side))
    return out

def funding_window(m):
    x,_,_,h=get("https://www.okx.com/api/v5/public/funding-rate?instId="+m)
    assert x["code"]=="0" and x["data"][0]["instId"]==m
    z=x["data"][0];n=int(z["fundingTime"])/1000
    assert n>time.time()+250, "funding boundary or unknown schedule"
    return n,h

def sample(x):
    v,m,f=x
    try:
        f=face(m) if v=="okx" else f
        n,fh=funding_window(m) if v=="okx" else (None,None)
        a=feature(v,m,f)
        log("FEATURE",{k:v for k,v in a.items() if k!="book"}|({"book_hash":a["book"]["hash"]} if "book" in a else {}))
        if "error" in a:return []
        opts=hypotheses(a)
        if not opts:return []
        signal=time.time();q=book(v,m,f)
        assert q["s"]>=signal and q["t"]-a["observed"]<=5, 'post-signal quote/feature freshness'
        results=[]
        for hyp,side in opts:
            filled=take(q,side,budget=D(100000 if v=="upbit" else 100))
            if not filled:continue
            lot=LOTS.get(m,D(".00000001"));qty=(filled[0]/lot).to_integral_value(rounding=ROUND_DOWN)*lot
            if qty<=0:continue
            filled=take(q,side,qty=qty)
            if not filled:continue
            log("ENTRY",dict(v=v,m=m,hypothesis=hyp,side=side,qty=filled[0],notional=filled[1],book_hash=q["hash"],funding_hash=fh,signal=signal,research=True))
            results.append((v,m,f,hyp,side,q,filled,n))
        return results
    except Exception as e:
        log("BLOCK",dict(v=v,m=m,error=type(e).__name__+":"+str(e)));return []

def mark(entry,horizon):
    v,m,f,hyp,side,q,(qty,cost),n=entry
    try:
        time.sleep(max(0,q["t"]+horizon-time.time()))
        after=book(v,m,f);assert n is None or after["t"]<n
        assert 0<=after["t"]-q["t"]-horizon<=5,"late forward mark"
        ex=take(after,-side,qty=qty)
        if not ex:
            log("UNRESOLVED_DEPTH",dict(v=v,m=m,hypothesis=hyp,horizon_s=horizon));return
        pnl=side*(ex[1]-cost)-(ex[1]+cost)*D(".001")
        log("FORWARD",dict(v=v,m=m,hypothesis=hyp,side=side,horizon_s=horizon,net_pct=pnl/cost*100,pnl=pnl,entry_hash=q["hash"],exit_hash=after["hash"],hold_sec=after["t"]-q["t"],funding_boundary_crossed=False,score_eligible=False))
    except Exception as e:log("BLOCK",dict(v=v,m=m,hypothesis=hyp,horizon_s=horizon,error=type(e).__name__+":"+str(e)))

if __name__=="__main__":
    chosen=select();log("DESIGN",dict(markets=len(chosen),hypotheses=["burst","reversal"],horizons=[60,180],fee_per_leg=".001",research=True))
    # Schedule marks immediately after entries, and preserve each entry's own clock.
    from concurrent.futures import as_completed
    with ThreadPoolExecutor(max_workers=4) as observe,ThreadPoolExecutor(max_workers=60) as marks:
        futures=[observe.submit(sample,x) for x in chosen]
        marks_f=[]
        for pending in as_completed(futures):
            for entry in pending.result():
                for h in (60,180):marks_f.append(marks.submit(mark,entry,h))
        for pending in as_completed(marks_f):pending.result()
