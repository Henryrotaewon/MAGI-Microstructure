"""Public-only Binance USD-M perpetual market evidence; never orders or credentials.
https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/
Actual notional/leverage brackets require a separate verified source: never infer
them from the deprecated exchangeInfo margin percentages. PAPER, not scored.
"""
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_DOWN
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import argparse,json
from preflight import D,Quote,age,dec,require,Blocked,encode
from dot_public_upbit import millis
from dot_public_capture import Archive,capture_public
from readiness_v2 import aware
from datetime import datetime,timezone

def data(c,k,m):
    require(c.venue=="binance" and c.kind==k and c.market==m and c.status==200,"Binance response unavailable/mismatch")
    try:x=json.loads(c.raw,parse_float=D)
    except (ValueError,TypeError) as e:raise Blocked("invalid Binance JSON") from e
    require(not isinstance(x,dict) or "code" not in x,"Binance business error")
    return x

@dataclass(frozen=True)
class Contract:
    market:str
    tick:D
    book_step:D
    market_step:D
    min_qty:D
    max_qty:D
    min_notional:D
    liquidation_fee:D
    def quantity(self,desired,mark):
        q=(dec(desired,positive=True)/self.market_step).to_integral_value(rounding=ROUND_DOWN)*self.market_step
        require(self.min_qty<=q<=self.max_qty and q*dec(mark,positive=True)>=self.min_notional,"market quantity/notional filter")
        return q

def instrument(c,m,now):
    require(timedelta(0)<=aware(now)-aware(c.received)<=timedelta(minutes=15),"expired specification")
    x=data(c,"instrument",m)
    try:
        rows=[r for r in x["symbols"] if r["symbol"]==m]
        require(len(rows)==1,"missing/duplicate instrument")
        s=rows[0];require(s["contractType"]=="PERPETUAL" and s["status"]=="TRADING" and s["baseAsset"]==m.removesuffix("USDT") and s["quoteAsset"]==s["marginAsset"]=="USDT","not active USDT linear perpetual")
        filters={}
        for f in s["filters"]:
            require(f["filterType"] not in filters,"duplicate filter");filters[f["filterType"]]=f
        p,l,ml,n=(filters[k] for k in ("PRICE_FILTER","LOT_SIZE","MARKET_LOT_SIZE","MIN_NOTIONAL"))
        tick,bookstep,step,lo,hi,mn=map(lambda v:dec(v,positive=True),(p["tickSize"],l["stepSize"],ml["stepSize"],ml["minQty"],ml["maxQty"],n["notional"]))
        fee=dec(s["liquidationFee"])
        require(lo<=hi and lo%step==hi%step==0 and 0<=fee<1,"invalid market filters")
        return Contract(m,tick,bookstep,step,lo,hi,mn,fee)
    except (KeyError,TypeError) as e:raise Blocked("missing instrument fields") from e

def book(c,ct,signal,now):
    require(aware(signal)<aware(c.requested)<=aware(c.received)<=aware(now),"post-signal request required")
    age(now,c.requested);x=data(c,"swap_book",ct.market)
    try:
        # T = transaction time; E = output/event time. Both required.
        t,e=millis(x["T"]),millis(x["E"]);age(now,e)
        require(t<=e<=c.received and type(x["lastUpdateId"]) is int and x["lastUpdateId"]>0,"invalid sequence/time")
        def levels(side):
            require(isinstance(x[side],list),"bad depth")
            out=[]
            for level in x[side]:
                require(isinstance(level,list) and len(level)==2,"bad level")
                p,q=(dec(v,positive=True) for v in level)
                require(p%ct.tick==q%ct.book_step==0,"misaligned depth")
                out.append((p,q))
            return tuple(out)
        q=Quote("binance",ct.market.removesuffix("USDT")+"/USDT","linear",
            "binance:"+ct.market+":"+str(x["lastUpdateId"]),t,c.received,levels("bids"),levels("asks"));q.validate(now,signal)
        return q
    except (KeyError,TypeError,OverflowError) as exc:raise Blocked("invalid futures book") from exc

def mark(c,m,now):
    age(now,c.requested);age(now,c.received)
    x=data(c,"mark",m);require(isinstance(x,dict) and x.get("symbol")==m,"mark identity mismatch")
    t=millis(x.get("time"));age(now,t);require(t<=c.received,"mark after receipt")
    return dec(x.get("markPrice"),positive=True),t

def funding(c,m):
    x=data(c,"funding_history",m);require(isinstance(x,list) and x,"empty funding history")
    out={}
    for row in x:
        require(isinstance(row,dict) and row.get("symbol")==m,"funding identity mismatch")
        t=millis(row.get("fundingTime"));require(t<=c.received and t not in out,"future/duplicate funding")
        # Only settled history, including actual settlement mark. No premiumIndex estimate.
        out[t]=(dec(row.get("fundingRate")),dec(row.get("markPrice"),positive=True))
    return sorted(out.items())

def inspect(a,m):
    market=m["market"]; caps={k:a.read(v) for k,v in m["refs"].items()}
    observed={k:datetime.fromisoformat(v) for k,v in m["observed"].items()};signal=datetime.fromisoformat(m["signal"])
    out=dict(market=market,score_eligible=False,status={k:c.status for k,c in caps.items()},parsed={},blocked={})
    for k in ("instrument","swap_book","mark","funding_history"):
        try:
            if k=="instrument":val=instrument(caps[k],market,observed[k]).__dict__
            elif k=="swap_book":
                ct=instrument(caps["instrument"],market,observed[k]);q=book(caps[k],ct,signal,observed[k])
                val=dict(bid=q.bids[0],ask=q.asks[0],venue_at=q.venue_at,receipt=q.receipt)
            elif k=="mark":val=mark(caps[k],market,observed[k])
            else:val=funding(caps[k],market)
            out["parsed"][k]=val
        except (Blocked,KeyError,TypeError,ValueError,OverflowError) as e:out["blocked"][k]=str(e)
    out["remaining"]=["authenticated notional/leverage brackets or independently reproducible official public tier evidence (no account access)",
        "all-in liquidation and integrated durable derivative accounting","common fixture and production approval"]
    return out

def sample(root,market):
    a=Archive(root/"raw");signal=datetime.now(timezone.utc)
    def get(k):
        ref=capture_public(a,"binance",k,market);return k,ref,datetime.now(timezone.utc).isoformat()
    first=get("instrument")
    with ThreadPoolExecutor(max_workers=3) as pool:entries=[first,*pool.map(get,("swap_book","mark","funding_history"))]
    m=dict(market=market,signal=signal.isoformat(),refs={k:r for k,r,t in entries},observed={k:t for k,r,t in entries})
    with (root/"manifest.json").open("x") as f:json.dump(m,f,sort_keys=True)
    return inspect(a,m)
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root",type=Path)
    p.add_argument("--capture",action="store_true");p.add_argument("--market",default="BTCUSDT")
    x=p.parse_args()
    out=sample(x.root,x.market) if x.capture else inspect(Archive(x.root/"raw"),json.loads((x.root/"manifest.json").read_text()))
    print(json.dumps(out,default=encode,sort_keys=True))
