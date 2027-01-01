"""Read-only, non-scored OKX USDT linear swaps evidence.
https://www.okx.com/docs-v5/en/ ; no credentials, order, or funding substitution.
Book quantities transformed from contracts to base units before Depth accounting.
An actual historical realized rate alone does NOT establish the settlement mark.
"""
import argparse, json
from dataclasses import dataclass
from datetime import datetime,timezone,timedelta
from decimal import ROUND_DOWN
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from preflight import D, Quote, age, dec, require, Blocked, encode
from dot_public_capture import Archive, capture_public
from dot_public_upbit import millis
from readiness_v2 import aware

def rows(c,kind,market):
    require(c.venue=="okx" and c.kind==kind and c.market==market and c.status==200,
            "OKX response unavailable or mismatched")
    try:
        x=json.loads(c.raw,parse_float=D)
        require(x["code"]=="0" and isinstance(x["data"],list) and x["data"]
                and all(isinstance(row,dict) for row in x["data"]),"OKX business error")
        return x["data"]
    except (ValueError,TypeError,KeyError) as e:
        raise Blocked("invalid OKX response") from e

def one(rows):
    require(len(rows)==1,"missing/duplicate OKX row")
    return rows[0]

def stamp(s):
    require(isinstance(s,str) and s.isascii() and s.isdecimal(),"bad OKX timestamp")
    return millis(int(s))

@dataclass(frozen=True)
class Contract:
    market:str
    face:D
    lot:D
    minimum:D
    tick:D
    def floor(self,base_qty):
        n=dec(base_qty,positive=True)/self.face
        n=(n/self.lot).to_integral_value(rounding=ROUND_DOWN)*self.lot
        require(n>=self.minimum,"below minimum contract quantity")
        return n
    def base(self,contracts):
        return dec(contracts,positive=True)*self.face

def instrument(c,market,now):
    require(timedelta(0)<=aware(now)-aware(c.received)<=timedelta(minutes=15),"instrument expired")
    x=one(rows(c,"instrument",market)); base=market.removesuffix("-USDT-SWAP")
    try:
        require(x["instId"]==market and x["instType"]=="SWAP" and x["state"]=="live"
            and x["ctType"]=="linear" and x["ctValCcy"]==base and x["settleCcy"]=="USDT",
            "not active USDT linear base-valued swap")
        require(x.get("ctMult") in ("1",""),"unsupported contract multiplier")
        face,lot,minimum,tick=(dec(x[k],positive=True) for k in ("ctVal","lotSz","minSz","tickSz"))
        require(minimum%lot==0,"minimum not aligned to lot")
        return Contract(market,face,lot,minimum,tick)
    except (KeyError,TypeError) as e:raise Blocked("contract fields unavailable") from e

def book(c,contract,signal,now):
    require(aware(signal)<aware(c.requested)<=aware(c.received)<=aware(now),"post-signal request required")
    age(now,c.requested)
    x=one(rows(c,"swap_book",contract.market))
    try:
        t=stamp(x["ts"])
        def levels(side):
            require(isinstance(x[side],list),"bad depth")
            result=[]
            for level in x[side]:
                require(isinstance(level,list) and len(level)==4,"bad depth level")
                p,q=dec(level[0],positive=True),dec(level[1],positive=True)
                require(p%contract.tick==0 and q%contract.lot==0,"misaligned depth")
                result.append((p,contract.base(q)))
            return tuple(result)
        q=Quote("okx",contract.market.removesuffix("-SWAP").replace("-","/"),"linear",
                "okx:"+contract.market+":"+x["ts"],t,c.received,levels("bids"),levels("asks"))
        q.validate(now,signal)
        return q
    except (KeyError,TypeError,OverflowError) as e:raise Blocked("bad swap book") from e

def mark(c,market,now):
    age(now,c.requested);age(now,c.received)
    x=one(rows(c,"mark",market))
    require(x.get("instId")==market and x.get("instType")=="SWAP","mark identity mismatch")
    t=stamp(x.get("ts"));age(now,t);require(t<=c.received,"mark after receipt")
    return (dec(x.get("markPx"),positive=True),t)

def funding(c,market):
    result={}
    require(c.kind in ("funding_history","funding_history_wide"),"not realized funding history")
    for x in rows(c,c.kind,market):
        require(x.get("instId")==market and x.get("instType")=="SWAP","funding identity mismatch")
        t=stamp(x.get("fundingTime"))
        require(t<=c.received and t not in result,"future/duplicate settlement")
        # Never substitute forecast fundingRate for missing realizedRate.
        result[t]=dec(x.get("realizedRate"))
    return sorted(result.items())

def funding_schedule(c,market,at):
    x=one(rows(c,"funding_schedule",market));age(at,c.received)
    require(x.get("instId")==market and x.get("instType")=="SWAP","funding schedule identity")
    a,b=stamp(x["fundingTime"]),stamp(x["nextFundingTime"])
    require(stamp(x["ts"])<=c.received,"future schedule timestamp")
    require(a<b and a.second==b.second==0 and a.microsecond==b.microsecond==0,"invalid settlement schedule")
    require(a>at,"settlement boundary in progress, no new entry")
    return a,b
def settlement_mark(c,market,settled,at):
    require(c.venue=="okx" and c.market==market and c.status==200 and c.kind==f"settle_mark_{int(settled.timestamp()*1000)}",
            "settlement candle identity")
    require(settled+timedelta(minutes=1)<=c.received<=at,"settlement candle not completed/observed")
    x=json.loads(c.raw,parse_float=D);require(x["code"]=="0","OKX candle business error")
    matches=[r for r in x["data"] if isinstance(r,list) and len(r)==6 and stamp(r[0])==settled]
    require(len(matches)==1 and matches[0][-1]=="1","missing exact completed mark candle")
    o,h,l,close=map(lambda v:dec(v,positive=True),matches[0][1:5])
    require(l<=min(o,close)<=max(o,close)<=h,"invalid mark candle")
    # opening mark of the official minute commencing the settlement, not
    # later close/high/low. This is the disclosed public timestamp proxy.
    return o
def tiers(c,market,contract):
    require(contract.market==market and contract.lot>0,"tier contract identity missing")
    family=market.removesuffix("-SWAP")
    result=[]
    for x in rows(c,"tiers",market):
        require(x.get("instFamily")==family or (not x.get("instFamily") and x.get("uly")==family),"wrong tier family")
        try:
            lo,hi,mmr,imr,lev=(dec(x[k]) for k in ("minSz","maxSz","mmr","imr","maxLever"))
            require(0<=lo<hi and lo%contract.lot==hi%contract.lot==0 and 0<mmr<=imr<=1 and lev>=1,"invalid margin tier")
            result.append(dict(tier=int(x["tier"]),min_contracts=lo,max_contracts=hi,mmr=mmr,imr=imr,max_leverage=lev))
        except (KeyError,TypeError,ValueError) as e:raise Blocked("tier fields unavailable") from e
    result.sort(key=lambda x:x["tier"])
    require([x["tier"] for x in result]==list(range(1,len(result)+1)) and
            result[0]["min_contracts"]==0 and
            all(b["min_contracts"]-a["max_contracts"] in (0,contract.lot)
                and a["mmr"]<=b["mmr"] and a["max_leverage"]>=b["max_leverage"]
                for a,b in zip(result,result[1:])),
            "non-contiguous or invalid tiers")
    return result

def inspect(a,manifest):
    market=manifest["market"]
    cap={k:a.read(v) for k,v in manifest["refs"].items()}
    observed={k:datetime.fromisoformat(v) for k,v in manifest["observed"].items()}
    signal=datetime.fromisoformat(manifest["signal"])
    out={"market":market,"score_eligible":False,"status":{k:c.status for k,c in cap.items()},"parsed":{},"blocked":{}}
    for kind in ("instrument","swap_book","mark","funding_history","tiers"):
        try:
            if kind=="instrument":
                ct=instrument(cap[kind],market,observed[kind]); val=ct.__dict__
            elif kind=="swap_book":
                ct=instrument(cap["instrument"],market,observed[kind])
                q=book(cap[kind],ct,signal,observed[kind]);val=dict(bid=q.bids[0],ask=q.asks[0],
                    venue_at=q.venue_at,receipt=q.receipt)
            elif kind=="mark":val=mark(cap[kind],market,observed[kind])
            elif kind=="funding_history":val=funding(cap[kind],market)
            else:
                ct=instrument(cap["instrument"],market,observed[kind])
                val=tiers(cap[kind],market,ct)
            out["parsed"][kind]=val
        except (Blocked,KeyError,TypeError,ValueError,OverflowError) as exc:out["blocked"][kind]=str(exc)
    out["remaining"]=["settlement-time mark evidence","isolated liquidation execution and all-in charges",
                      "integrated durable derivative ledger","host common fixture and production approval"]
    return out

def sample(root,market):
    a=Archive(root/"raw")
    signal=datetime.now(timezone.utc)
    def get(k):
        ref=capture_public(a,"okx",k,market);return k,ref,datetime.now(timezone.utc).isoformat()
    kinds=("instrument","swap_book","mark","funding_history","tiers")
    # Instruments should be acquired before the book; other contemporaneous evidence parallel.
    first=get("instrument")
    with ThreadPoolExecutor(max_workers=4) as pool: entries=[first,*pool.map(get,kinds[1:])]
    m=dict(market=market,signal=signal.isoformat(),refs={k:r for k,r,t in entries},
           observed={k:t for k,r,t in entries})
    with (root/"manifest.json").open("x") as f:json.dump(m,f,sort_keys=True)
    return inspect(a,m)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root",type=Path)
    p.add_argument("--capture",action="store_true");p.add_argument("--market",default="BTC-USDT-SWAP")
    x=p.parse_args()
    result=sample(x.root,x.market) if x.capture else inspect(Archive(x.root/"raw"),json.loads((x.root/"manifest.json").read_text()))
    print(json.dumps(result,default=encode,sort_keys=True))
