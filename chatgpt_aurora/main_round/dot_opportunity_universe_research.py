"""Opportunity-first universe study. Live public reads only, no orders or balances."""
import json,time,urllib.request,math,itertools
from pathlib import Path
from hashlib import sha256
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from datetime import datetime,timezone
P=Path("opportunity_evidence");P.mkdir(exist_ok=True)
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
selected.update(["BTC","ETH"])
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
cross=[];costs=[]
for s in sorted(selected):
    venues=[v for v in dom if s in allm[v]]
    with ThreadPoolExecutor(max_workers=4) as ex:books=list(ex.map(lambda v:try_book(v,s),venues))
    good=[x for x in books if "error" not in x]
    for a in good:
        for k in [100000,500000,1000000]:
            r=rr(a,a,D(k))
            if r is not None:costs.append(dict(s=s,v=a["v"],budget=k,cost_pct=-r,move_day=allm[a["v"]][s]["move"],turnover=allm[a["v"]][s]["turnover"],quote_sha=a["hash"]))
    for a,b in itertools.permutations(good,2):
        if abs(a["at"]-b["at"])<=2:
            for k in [100000,500000]:
                p=rr(a,b,D(k))
                if p is not None:cross.append(dict(s=s,buy=a["v"],sell=b["v"],budget=k,net_pct=p,quote_sha=[a["hash"],b["hash"]]))
    log("BOOK",dict(symbol=s,venues=[dict(v=a["v"],hash=a.get("hash"),error=a.get("error")) for a in books]));time.sleep(.5)
log("CROSS",dict(qualified=sum(x["net_pct"]>=D(".01") for x in cross),comparisons=len(cross),top=sorted(cross,key=lambda x:x["net_pct"],reverse=True)[:12],note="Hypothetical independent inventory; not fills, no capital transfer considered."))
# Prioritize potential move relative to cost, not evidence of predictive edge.
for k in [100000,500000,1000000]:
    a=[x for x in costs if x["budget"]==k and x["cost_pct"]>0]
    log("DIRECTIONAL",dict(budget=k,observed_routes=len(a),top=sorted(a,key=lambda x:abs(x["move_day"])/x["cost_pct"],reverse=True)[:12]))
# Verify exact futures contract units and book depth for dynamic leading movers on both venues.
for v in ["OKX","Gate"]:
    m=allm[v];top=sorted(m,key=lambda s:m[s]["turnover"],reverse=True)[:50];shortlist=sorted(top,key=lambda s:abs(m[s]["move"]),reverse=True)[:4]
    for s in shortlist:
        try:
            if v=="OKX":
                spec,_,_,sh=get("https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId="+s)
                a=spec["data"][0];assert a["ctType"]=="linear" and a["ctValCcy"]==s.split("-")[0];face=n(a["ctVal"])*n(a.get("ctMult") or 1)
                x,t,at,h=get("https://www.okx.com/api/v5/market/books?instId="+s+"&sz=20");x=x["data"][0];ts=n(x["ts"])/1000
                asks=[(n(y[0]),n(y[1])*face) for y in x["asks"]];bids=[(n(y[0]),n(y[1])*face) for y in x["bids"]]
            else:
                spec,_,_,sh=get("https://api.gateio.ws/api/v4/futures/usdt/contracts/"+s);face=n(spec["quanto_multiplier"])
                x,t,at,h=get("https://api.gateio.ws/api/v4/futures/usdt/order_book?contract="+s+"&limit=20&with_id=true");ts=n(x["update"])
                asks=[(n(y["p"]),abs(n(y["s"]))*face) for y in x["asks"]];bids=[(n(y["p"]),abs(n(y["s"]))*face) for y in x["bids"]]
            assert asks and bids and 0<=n(at)-ts<=5
            a=dict(v=v,asks=asks,bids=bids);r=rr(a,a,D(500));log("FUTURES",dict(venue=v,symbol=s,move24h=m[s]["move"],notional_usdt=500,book_hash=h,spec_hash=sh,face=face,roundtrip_cost_pct=None if r is None else -r,side_candidate="LONG" if m[s]["move"]>0 else "SHORT",note="Directional candidate not signal; funding liquidation/tier still need verification."))
        except Exception as e:log("FUTURES_ERROR",dict(v=v,s=s,error=str(e)))
