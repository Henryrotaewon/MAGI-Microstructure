"""Read-only forward research; never imports engine, writes arena state or sends orders.
Two independent counterfactual ledgers, same initial capital, never combine P&L.
Input JSONL snapshots from Binance USD-M BTCUSDT public endpoints.
"""
import json, math, statistics, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

FEE=.001  # conservative research assumption per side; verify before deployment
SLIP=.0005
CAP=.25
RISK=.01
STOP=.012
MAX_HOLD=1800
FUND_BUFFER=120
MIN_START=1798365600  # 2026-12-27 10:00 UTC; no retrospective selection
ORIGIN="https://fapi.binance.com"

def fetch(path):
    with urllib.request.urlopen(ORIGIN+path,timeout=5) as r:
        return json.load(r)

def collect():
    start=time.time()
    with ThreadPoolExecutor(max_workers=3) as ex:
        kl,pm,book=ex.map(fetch, ("/fapi/v1/klines?symbol=BTCUSDT&interval=1m&limit=65",
            "/fapi/v1/premiumIndex?symbol=BTCUSDT","/fapi/v1/depth?symbol=BTCUSDT&limit=20"))
    now=time.time()
    if now-start>8: raise ValueError("collection delay")
    return dict(t=now,book_t=book["E"]/1000,mark_t=pm["time"]/1000,
                next_funding=pm["nextFundingTime"]/1000,mark=float(pm["markPrice"]),
                bids=book["bids"],asks=book["asks"],
                closes=[[r[0]/1000,float(r[4])] for r in kl if r[6]<now*1000])

def valid(o):
    t=o["t"]; c=o["closes"][-60:]
    if not all(math.isfinite(float(o[k])) for k in ("t","book_t","mark_t","mark","next_funding")): return False
    if t<MIN_START or not 0<=t-o["book_t"]<=15 or not 0<=t-o["mark_t"]<=15: return False
    if o["mark"]<=0 or o["next_funding"]<=t: return False
    if len(c)!=60 or not 0<=t-c[-1][0]-60<=90: return False
    if any(b[0]-a[0]!=60 for a,b in zip(c,c[1:])): return False
    if any(not math.isfinite(x[1]) or x[1]<=0 for x in c): return False
    for k in ("bids","asks"):
        if not o[k] or any(not math.isfinite(float(p)) or not math.isfinite(float(q)) or min(float(p),float(q))<=0 for p,q in o[k]): return False
    bids=[float(x[0]) for x in o["bids"]]; asks=[float(x[0]) for x in o["asks"]]
    return bids==sorted(bids,reverse=True) and asks==sorted(asks) and 0<asks[0]/bids[0]-1<=.0025

def signal(o,kind):
    c=[p for _,p in o["closes"][-60:]]
    p=c[-1]; ma=statistics.mean(c[-30:-1]); sd=statistics.pstdev(c[-30:-1])
    z=(p-ma)/sd if sd else 0
    r15=p/c[-16]-1; r60=p/c[0]-1
    if kind=="trend":
        if p>max(c[-16:-1]) and r15>.003 and r60>0: return 1
        if p<min(c[-16:-1]) and r15<-.003 and r60<0: return -1
    elif kind=="revert" and abs(r60)<.008:
        if z<-2 and p>c[-2]: return 1
        if z>2 and p<c[-2]: return -1
    return 0

def fill(o,side,qty):
    levels=o["asks" if side==1 else "bids"]
    remaining=qty; cost=0.
    for p,q in levels:
        p,q=float(p),float(q)
        x=min(remaining,q*.1); cost+=x*p; remaining-=x
        if remaining<=qty*1e-10: return cost/qty*(1+side*SLIP)
    return None

@dataclass
class Position:
    side:int
    qty:float
    price:float
    entered:float
    funding:float
    fee:float

class Research:
    def __init__(self,kind,capital):
        if kind not in ("trend","revert") or not math.isfinite(capital) or capital<=0: raise ValueError("invalid inputs")
        self.kind=kind; self.cash=self.initial=self.peak=capital
        self.pos=None; self.last=0; self.bar=0; self.mdd=0.; self.trades=[]; self.invalid=None
        self.cooldown=0; self.count=0; self.first=None; self.nav=capital

    def step(self,o):
        if self.invalid: return
        if not valid(o): self.invalid="invalid/stale observation"; return
        t=o["t"]
        if t<=self.last or (self.last and t-self.last>90):
            self.invalid="nonmonotonic observation or data gap"; return
        self.last=t; self.first=self.first or t; self.count+=1
        if self.pos:
            p=self.pos
            if t>=p.funding or o["next_funding"]!=p.funding:
                self.invalid="funding crossed or schedule changed; do not score"; return
            px=fill(o,-p.side,p.qty)
            if px is None: self.invalid="insufficient exit depth"; return
            pnl=p.side*p.qty*(px-p.price)-p.qty*px*FEE
            self.nav=self.cash+p.qty*p.price+pnl
            self.peak=max(self.peak,self.nav); self.mdd=max(self.mdd,1-self.nav/self.peak)
            # Full initial notional collateral. Fail closed on liquidation ambiguity.
            if p.qty*p.price+p.side*p.qty*(o["mark"]-p.price)<=.01*p.qty*o["mark"]:
                self.invalid="possible liquidation; no score"; return
            ret=pnl/(p.qty*p.price)
            if ret<=-STOP or ret>=.018 or t-p.entered>=MAX_HOLD or p.funding-t<=FUND_BUFFER:
                self.cash=self.nav; self.trades.append(pnl-p.fee); self.pos=None; self.cooldown=t+300
            return
        bar=o["closes"][-1][0]
        if bar==self.bar or t<self.cooldown: return
        self.bar=bar
        if o["next_funding"]-t<=MAX_HOLD+FUND_BUFFER: return
        side=signal(o,self.kind)
        if not side: return
        # Use only this independent sleeve's available cash; 1x isolated notional.
        notional=min(self.cash*CAP,self.cash*RISK/(STOP+2*(FEE+SLIP)))
        top=float(o["asks" if side==1 else "bids"][0][0])
        qty=notional/(top*(1+SLIP+.003))
        px=fill(o,side,qty)
        if px is None: return
        margin=qty*px; fee=margin*FEE
        if margin>notional or margin+fee>self.cash: return
        self.cash-=margin+fee; self.pos=Position(side,qty,px,t,o["next_funding"],fee)
        close=fill(o,-side,qty)
        if close is None: self.invalid="insufficient exit depth"; return
        self.nav=self.cash+margin+side*qty*(close-px)-qty*close*FEE
        self.peak=max(self.peak,self.nav); self.mdd=max(self.mdd,1-self.nav/self.peak)

    def report(self):
        return dict(strategy=self.kind,observations=self.count,first=self.first,last=self.last,
                    valid=self.invalid is None,error=self.invalid,trades=len(self.trades),
                    realized=sum(self.trades),nav=self.nav,net=self.nav-self.initial,mdd=self.mdd,
                    open=bool(self.pos),eligible=(not self.invalid and not self.pos and self.count>=960 and
                    self.last-self.first>=86400 and len(self.trades)>=20 and self.nav>self.initial and self.mdd<=.03))
def replay(path,capital):
    rs=[Research(k,capital) for k in ("trend","revert")]
    with open(path) as f:
        for line in f:
            try:
                o=json.loads(line)
                for r in rs: r.step(o)
            except (ValueError,KeyError,TypeError,IndexError,OverflowError):
                for r in rs: r.invalid="malformed observation"
    return [r.report() for r in rs]

if __name__=="__main__":
    if sys.argv[1]=="sample":
        print(json.dumps(collect(),allow_nan=False))
    elif sys.argv[1]=="replay":
        print(json.dumps(replay(sys.argv[2],float(sys.argv[3])),allow_nan=False))
