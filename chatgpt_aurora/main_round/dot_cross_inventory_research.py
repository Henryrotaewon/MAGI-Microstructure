"""Opportunity-first universe study. Live public reads only, no orders or balances."""
import json,time,urllib.request,math,itertools
from pathlib import Path
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D,ROUND_DOWN
from datetime import datetime,timezone
P=Path("cross_inventory_evidence");P.mkdir(exist_ok=True)
UA={"User-Agent":"MAGI-AURORA-PublicDataProbe/1.0","Accept":"application/json"}
FEE={"Upbit":D(".001"),"Bithumb":D(".0009"),"Coinone":D(".0005"),"DigitalX":D(".0005"),"OKX":D(".001"),"Gate":D(".001")}
U={"Upbit":"https://api.upbit.com/v1/ticker/all?quote_currencies=KRW","Bithumb":"https://api.bithumb.com/public/ticker/ALL_KRW","Coinone":"https://api.coinone.co.kr/public/v2/ticker_new/KRW","DigitalX":"https://api.digitalx.miraeasset.com/v2/tickers","OKX":"https://www.okx.com/api/v5/market/tickers?instType=SWAP","Gate":"https://api.gateio.ws/api/v4/futures/usdt/tickers"}
def log(k,x):
    line=k+" "+json.dumps(x,ensure_ascii=False,default=str);print(line,flush=True)
    with (P/"summary.jsonl").open("a") as f:f.write(line+"\n")
def get(url):
    t=time.time()
    with urllib.request.urlopen(urllib.request.Request(url,headers=UA),timeout=7) as r:
        if r.status!=200:raise ValueError(r.status)
        raw=r.read(4000000)
    at=time.time();h=sha256(raw).hexdigest();(P/(h+".json")).write_bytes(raw)
    return json.loads(raw),t,at,h
def n(x):return D(str(x))
def tickers(v):
    try:
        raw,t,at,h=get(U[v]);out={}
        if v=="Upbit":
            rows=[(x["market"][4:],x["trade_price"],x["signed_change_rate"]*100,x["acc_trade_price_24h"]) for x in raw if x["market"].startswith("KRW-")]
        elif v=="Bithumb":
            assert raw["status"]=="0000";rows=[(k,x["closing_price"],x["fluctate_rate_24H"],x["acc_trade_value_24H"]) for k,x in raw["data"].items() if isinstance(x,dict)]
        elif v=="Coinone":
            assert raw["result"]=="success";rows=[(x["target_currency"],x["last"],(n(x["last"])/n(x["first"])-1)*100,x["quote_volume"]) for x in raw["tickers"] if n(x["first"])>0]
        elif v=="DigitalX":
            assert raw["success"];rows=[(x["symbol"].split("_")[0].upper(),x["close"],x["priceChangePercent"],x["quoteVolume"]) for x in raw["data"] if x["symbol"].endswith("_krw")]
        elif v=="OKX":
            assert raw["code"]=="0";rows=[(x["instId"],x["last"],(n(x["last"])/n(x["open24h"])-1)*100,n(x["last"])*n(x["volCcy24h"])) for x in raw["data"] if x["instId"].endswith("-USDT-SWAP") and n(x["open24h"] or 0)>0 and x["volCcy24h"]]
        else:
            rows=[(x["contract"],x["last"],x["change_percentage"],x.get("volume_24h_quote") or x.get("volume_24h_usd") or 0) for x in raw]
        for sym,price,ret,vol in rows:
            try:
                if n(price)>0 and n(vol)>0:out[sym.upper()]=dict(last=n(price),move=n(ret),turnover=n(vol))
            except Exception:pass
        top=sorted(out,key=lambda s:out[s]["turnover"],reverse=True)[:50]
        hot=sorted(top,key=lambda s:abs(out[s]["move"]),reverse=True)[:8]
        log("UNIVERSE",dict(venue=v,markets=len(out),at=at,hash=h,hot=[dict(sym=s,**out[s]) for s in hot]))
        return out
    except Exception as e:log("UNIVERSE_ERROR",dict(venue=v,error=str(e)));return {}
with ThreadPoolExecutor(max_workers=6) as ex:
    allm=dict(zip(U,ex.map(tickers,U)))
dom=list(U)[:4]
common={}
for v in dom:
    for s,x in allm[v].items():common.setdefault(s,{})[v]=x
# Rank broad liquidity-filtered cross-market last-price gaps only as a shortlist.
candidates=[]
for s,vs in common.items():
    if s=="WAVES":continue # publicly confirmed delisting/blocked Upbit deposit; no actual transferable route
    if len(vs)>=2:
        p=[x["last"] for x in vs.values()]
        if sum(x["turnover"]>=D(10000000) for x in vs.values())>=2:candidates.append((max(p)/min(p)-1,s))
candidates.sort(reverse=True)
selected={s for _,s in candidates[:12]}
# No symbol list or venue bias: include the most volatile among each venue's liquid top 50.
for v in dom:
    m=allm[v];top=sorted(m,key=lambda s:m[s]["turnover"],reverse=True)[:50];selected.update(sorted(top,key=lambda s:abs(m[s]["move"]),reverse=True)[:2])
selected.update(["BTC","ETH"]);selected.discard("WAVES")
def book(v,s):
    if v=="Upbit":url="https://api.upbit.com/v1/orderbook?markets=KRW-"+s
    elif v=="Bithumb":url="https://api.bithumb.com/v1/orderbook?markets=KRW-"+s
    elif v=="Coinone":url="https://api.coinone.co.kr/public/v2/orderbook/KRW/"+s+"?size=15"
    else:url="https://api.digitalx.miraeasset.com/v2/orderbook?symbol="+s.lower()+"_krw"
    raw,t,at,h=get(url)
    if v in ("Upbit","Bithumb"):
        x=raw[0];assert x["market"]=="KRW-"+s;ts=n(x["timestamp"])/1000
        asks=[(n(y["ask_price"]),n(y["ask_size"])) for y in x["orderbook_units"]];bids=[(n(y["bid_price"]),n(y["bid_size"])) for y in x["orderbook_units"]]
    else:
        if v=="DigitalX":assert raw["success"];x=raw["data"]
        else:assert raw["result"]=="success" and raw["target_currency"].upper()==s;x=raw
        ts=n(x["timestamp"])/1000;asks=[(n(y["price"]),n(y["qty"])) for y in x["asks"]];bids=[(n(y["price"]),n(y["qty"])) for y in x["bids"]]
    assert asks and bids and asks[0][0]>=bids[0][0] and D(0)<=n(at)-ts<=D(5)
    return dict(v=v,s=s,asks=asks,bids=bids,at=at,ts=ts,hash=h,lat=at-t)
def take_buy(a,budget):
    rem=budget/(1+FEE[a["v"]]);q=D(0)
    for p,z in a["asks"]:
        v=min(rem,p*z*D(".1"));q+=v/p;rem-=v
        if rem<=0:return q
def take_sell(a,q):
    rem=q;rev=D(0)
    for p,z in a["bids"]:
        v=min(rem,z*D(".1"));rev+=v*p;rem-=v
        if rem<=0:return rev*(1-FEE[a["v"]])
def rr(a,b,budget):
    q=take_buy(a,budget)
    if q:
        rev=take_sell(b,q)
        if rev is not None:return (rev/budget-1)*100
def try_book(v,s):
    try:return book(v,s)
    except Exception as e:return dict(v=v,s=s,error=str(e))

# Independent research inventory, no transfer, no official position.
# A pair roundtrip returns each venue's coin inventory to its initial quantity.
# Selection uses pre-signal data; both entry books are then captured anew.
def buy_qty(a,qty):
    rem=qty;cash=D(0)
    for p,z in a["asks"]:
        v=min(rem,z*D(".1"));cash+=v*p;rem-=v
        if rem<=0:return cash*(1+FEE[a["v"]])
def paired(v,w,s):
    signal=time.time()
    with ThreadPoolExecutor(max_workers=2) as ex:
        a,b=list(ex.map(lambda v:try_book(v,s),(v,w)))
    if "error" in a or "error" in b:return None
    if abs(a["at"]-b["at"])>2 or time.time()-min(a["at"],b["at"])>5:return None
    if min(a["at"],b["at"])<signal:return None
    return a,b
def scout():
    options=[]
    for s in sorted(selected):
        venues=[v for v in dom if s in allm[v]]
        with ThreadPoolExecutor(max_workers=4) as ex:books=list(ex.map(lambda v:try_book(v,s),venues))
        good=[x for x in books if "error" not in x]
        for a,b in itertools.permutations(good,2):
            if abs(a["at"]-b["at"])>2:continue
            p=rr(a,b,D(100000))
            if p is not None and p>=D(".01"):
                options.append((p,s,a["v"],b["v"]))
        log("SCOUT",dict(s=s,venues=[dict(v=x["v"],hash=x.get("hash"),error=x.get("error")) for x in books]))
        time.sleep(.5)
    return sorted(options,reverse=True)
def entry(s,v,w):
    pair=paired(v,w,s)
    if not pair:return
    a,b=pair;q=take_buy(a,D(100000))
    if not q:return
    q=q.quantize(D(".00000001"),rounding=ROUND_DOWN)
    if q<=0:return
    cost=buy_qty(a,q);rev=take_sell(b,q)
    if cost is None or rev is None or (rev/cost-1)*100<D(".01"):return
    t=max(a["at"],b["at"])
    log("OPEN",dict(s=s,buy=v,sell=w,qty=q,cost=cost,rev=rev,net_pct=(rev/cost-1)*100,hashes=[a["hash"],b["hash"]],separate_inventory_required=True,research=True))
    return s,v,w,q,cost,rev,t
def forward(e,h):
    s,v,w,q,cost,rev,t=e
    time.sleep(max(0,t+h-time.time()))
    p=paired(w,v,s)
    if not p:return log("UNRESOLVED",dict(s=s,horizon=h))
    a,b=p
    if time.time()-t-h>5:return log("UNRESOLVED",dict(s=s,horizon=h,reason="late"))
    c=buy_qty(a,q);r=take_sell(b,q)
    if c is None or r is None:return log("UNRESOLVED",dict(s=s,horizon=h,reason="depth"))
    net=rev-cost+r-c
    log("CLOSE_MARK",dict(s=s,horizon=h,roundtrip_net_krw=net,net_on_entry_cost_pct=net/cost*100,capital_basis_note="entry cost only; pre-funded inventory also required",close_buy=w,close_sell=v,hashes=[a["hash"],b["hash"]],score_eligible=False))
opts=scout();log("SHORTLIST",dict(count=len(opts),rows=opts[:12]))
used=set();entries=[]
for _,s,v,w in opts:
    if s in used:continue
    used.add(s);e=entry(s,v,w)
    if e:
        entries.append(e)
        if len(entries)>=3:break
with ThreadPoolExecutor(max_workers=6) as ex:
    fs=[ex.submit(forward,e,h) for e in entries for h in (60,180)]
    for f in fs:f.result()
