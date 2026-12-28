"""Persistent isolated counterfactual futures books. Public data only, never the contest ledger."""
import copy, json, math, os, time, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import forward

SYMBOL="BTC-USDT-SWAP"
OKX_CLIENT="MAGI-AURORA-PublicDataProbe/1.0"
MODEL="futures-shadow-v1"
LEVERAGES=(1,8,10,20,50,75)
FEE=forward.FEE  # conservative research assumption, NOT a verified Binance account fee
INITIAL=1000.
STOP=forward.STOP
MAX_GAP=90

def okx_get(path):
    # Identify this application honestly, as recommended for Cloudflare 1010.
    request=urllib.request.Request("https://www.okx.com/api/v5/"+path,
        headers={"User-Agent":OKX_CLIENT,"Accept":"application/json"})
    with urllib.request.urlopen(request,timeout=5) as r:
        j=json.load(r)
    if j.get("code")!="0" or not j.get("data"):
        raise ValueError("OKX API rejected or empty: "+str(j.get("code")))
    return j["data"]

class OKX:
    def __init__(self):
        self.meta=None
        self.at=0

    def metadata(self):
        if self.meta is None or time.time()-self.at>600:
            i=okx_get("public/instruments?instType=SWAP&instId="+SYMBOL)[0]
            if (i["instId"],i["ctType"],i["settleCcy"],i["ctValCcy"],i["state"])!=(SYMBOL,"linear","USDT","BTC","live"):
                raise ValueError("unexpected contract")
            multiplier=float(i["ctVal"])*float(i.get("ctMult") or 1)
            lot,minimum=float(i["lotSz"]),float(i["minSz"])
            tiers=okx_get("public/position-tiers?instType=SWAP&tdMode=isolated&instFamily=BTC-USDT")
            tiers=[dict(min=float(x["minSz"]),max=float(x["maxSz"]),lever=float(x["maxLever"]),
                        imr=float(x["imr"]),mmr=float(x["mmr"])) for x in tiers
                   if x.get("instFamily",x.get("uly"))=="BTC-USDT"]
            if not tiers or not all(math.isfinite(n) for x in tiers for n in x.values()):
                raise ValueError("no verified isolated size tiers")
            if not all(math.isfinite(x) and x>0 for x in (multiplier,lot,minimum)):
                raise ValueError("invalid contract sizing")
            self.meta=dict(unit=multiplier,lot=lot,minimum=minimum,tiers=tiers)
            self.at=time.time()
        return self.meta

    def collect(self):
        meta=self.metadata()
        start=time.time()
        with ThreadPoolExecutor(max_workers=4) as p:
            candles,book,mark,funding=p.map(okx_get,(
                "market/candles?instId="+SYMBOL+"&bar=1m&limit=65",
                "market/books?instId="+SYMBOL+"&sz=20",
                "public/mark-price?instType=SWAP&instId="+SYMBOL,
                "public/funding-rate?instId="+SYMBOL))
        now=time.time()
        if now-start>8: raise ValueError("collection delay")
        b,m,f=book[0],mark[0],funding[0]
        if m["instId"]!=SYMBOL or f["instId"]!=SYMBOL: raise ValueError("symbol mismatch")
        # fundingTime is the current upcoming settlement; do not skip a recent/missed settlement.
        ft=float(f["fundingTime"])/1000
        if not ft>now: raise ValueError("funding schedule stale")
        return dict(source="okx",t=now,book_t=float(b["ts"])/1000,mark_t=float(m["ts"])/1000,
            mark=float(m["markPx"]),next_funding=ft,funding_rate=float(f["fundingRate"]),
            bids=[[float(x[0]),float(x[1])*meta["unit"]] for x in b["bids"]],
            asks=[[float(x[0]),float(x[1])*meta["unit"]] for x in b["asks"]],
            closes=sorted([[float(r[0])/1000,float(r[4])] for r in candles if r[8]=="1"]),
            meta=meta,meta_t=self.at)

def tier_for(o,qty):
    m=o["meta"]
    contracts=qty/m["unit"]
    return next((x for x in sorted(m["tiers"],key=lambda z:z["max"])
                 if x["min"]-1e-8<=contracts<=x["max"]+1e-8 and
                 0<x["mmr"]<x["imr"]<=1 and x["lever"]>=1),None)

def check(o,source):
    if o.get("source")!=source or not forward.valid(o): raise ValueError("invalid/stale quote or wrong source")
    if max(o["t"]-o["book_t"],o["t"]-o["mark_t"])>5: raise ValueError("quote older than five seconds")
    midpoint=(float(o["bids"][0][0])+float(o["asks"][0][0]))/2
    if abs(o["mark"]/midpoint-1)>.005: raise ValueError("mark/book divergence")
    if source=="okx" and not 0<=o["t"]-o["meta_t"]<=650: raise ValueError("stale contract tiers")

def new(source,kind,lev):
    return dict(source=source,kind=kind,lev=lev,cash=INITIAL,nav=INITIAL,peak=INITIAL,mdd=0.,
                last=0.,first=0.,count=0,total=0,bar=0,pending=None,pos=None,closed=0,wins=0,
                realized=0.,fees=0.,cooldown=0.,gaps=0,invalid=None,blocked=None,events=[])

def event(r,e):
    r["events"]=(r["events"]+[e])[-100:]

def mark_nav(r,nav):
    r["nav"]=nav;r["peak"]=max(r["peak"],nav);r["mdd"]=max(r["mdd"],1-nav/r["peak"])

def update(r,o):
    check(o,r["source"])
    if r["invalid"]: return
    t=o["t"]; p=r["pos"]; lev=r["lev"]
    if r["last"] and t<=r["last"]: return
    if r["last"] and t-r["last"]>MAX_GAP:
        r["gaps"]+=1;r["pending"]=None
        if p:
            r["invalid"]="open-position data gap; no invented close";return
        r["first"]=0;r["count"]=0
    r["last"]=t;r["first"]=r["first"] or t;r["count"]+=1;r["total"]+=1
    # Keep last rejection visible until a new attempt or successful fill.
    if p:
        if t>=p["funding"] or o["next_funding"]!=p["funding"]:
            r["invalid"]="funding crossing/schedule change; no invented settlement";return
        mmr=p["mmr"]
        if r["source"]=="okx":
            tier=tier_for(o,p["qty"])
            if not tier or lev>tier["lever"] or 1/lev+1e-9<tier["imr"]:
                r["invalid"]="tier changed while open";return
            mmr=max(mmr,tier["mmr"])
        equity=p["margin"]+p["side"]*p["qty"]*(o["mark"]-p["price"])
        if equity<=p["qty"]*o["mark"]*(mmr+FEE):
            r["invalid"]="possible liquidation; no fabricated fill";return
        px=forward.fill(o,-p["side"],p["qty"])
        if px is None:
            r["invalid"]="insufficient exit depth";return
        fee=p["qty"]*px*FEE
        pnl=p["side"]*p["qty"]*(px-p["price"])-fee
        mark_nav(r,r["cash"]+p["margin"]+pnl)
        ret=pnl/(p["qty"]*p["price"])
        reason=("stop" if ret<=-STOP else "target" if ret>=.018 else
                "timeout" if t-p["entered"]>=forward.MAX_HOLD else
                "funding_buffer" if p["funding"]-t<=forward.FUND_BUFFER else None)
        if reason:
            net=pnl-p["fee"]
            r["cash"]=r["nav"];r["closed"]+=1;r["wins"]+=int(net>0)
            r["realized"]+=net;r["fees"]+=fee;r["pos"]=None;r["cooldown"]=t+300
            event(r,dict(action="close",t=t,price=px,qty=p["qty"],side=p["side"],net=net,fee=fee,reason=reason))
        return
    if r["mdd"]>=.03 or r["cash"]<=0:
        r["blocked"]="3% shadow drawdown stop";r["pending"]=None;return
    pending=r["pending"];r["pending"]=None
    if pending and 0<t-pending["t"]<=45 and t>=r["cooldown"] and o["next_funding"]-t>forward.MAX_HOLD+forward.FUND_BUFFER:
        r["blocked"]=None
        side=pending["side"];top=float(o["asks" if side==1 else "bids"][0][0])
        notional=min(r["cash"]*.25,r["cash"]*.01/(STOP+2*(FEE+forward.SLIP)))
        qty=notional/(top*(1+forward.SLIP+.003))
        mmr=.01
        if r["source"]=="okx":
            m=o["meta"];contracts=math.floor(qty/m["unit"]/m["lot"])*m["lot"]
            qty=contracts*m["unit"]
            tier=tier_for(o,qty)
            if contracts<m["minimum"] or not tier or lev>tier["lever"] or 1/lev+1e-9<tier["imr"]:
                r["blocked"]="contract size/leverage tier not permitted";return
            mmr=tier["mmr"]
        elif lev!=1:
            r["blocked"]="Binance account-specific leverage bracket not verified";return
        # Reject leverage if stop plus costs and a buffer would approach maintenance margin.
        if 1/lev<=mmr+STOP+2*(FEE+forward.SLIP)+.002:
            r["blocked"]="stop cannot precede maintenance buffer";return
        if qty<=0: return
        px=forward.fill(o,side,qty);close=forward.fill(o,-side,qty)
        if px is None or close is None:
            r["blocked"]="insufficient depth";return
        value=qty*px;margin=value/lev;fee=value*FEE
        if value>notional or margin+fee>r["cash"]:
            r["blocked"]="position/cash cap";return
        r["cash"]-=margin+fee;r["fees"]+=fee
        r["pos"]=dict(side=side,qty=qty,price=px,margin=margin,entered=t,funding=o["next_funding"],fee=fee,mmr=mmr,source=r["source"])
        mark_nav(r,r["cash"]+margin+side*qty*(close-px)-qty*close*FEE)
        event(r,dict(action="open",t=t,price=px,qty=qty,side=side,margin=margin,fee=fee))
        return
    bar=o["closes"][-1][0]
    if bar==r["bar"] or t<r["cooldown"]: return
    r["bar"]=bar
    side=forward.signal(o,r["kind"])
    if side and o["next_funding"]-t>forward.MAX_HOLD+forward.FUND_BUFFER:
        r["pending"]=dict(side=side,t=t)

class Books:
    def __init__(self,path):
        self.path=Path(path)
        if self.path.exists():
            self.state=json.loads(self.path.read_text())
            if self.state["model"]!=MODEL: raise ValueError("unknown shadow schema; no reset")
        else:
            self.state=dict(model=MODEL,books=[new(s,k,l) for s in ("binance","okx")
                 for k in ("trend","revert") for l in ((1,) if s=="binance" else LEVERAGES)],
                 health={})
    def save(self):
        tmp=self.path.with_suffix(".tmp")
        with tmp.open("w") as f:
            json.dump(self.state,f,allow_nan=False,separators=(",",":"));f.flush();os.fsync(f.fileno())
        os.replace(tmp,self.path)
    def sample(self,source,o):
        check(o,source)
        # A malformed quote cannot partially advance one source's books.
        working=copy.deepcopy(self.state["books"])
        for r in working:
            if r["source"]==source: update(r,o)
        self.state["books"]=working
        self.state["health"][source]=dict(ok=True,t=o["t"],mark=o["mark"],
              next_funding=o["next_funding"],book_age_s=round(o["t"]-o["book_t"],3),mark_age_s=round(o["t"]-o["mark_t"],3),max_leverage=max(x["lever"] for x in o["meta"]["tiers"]) if source=="okx" else None)
        if source=="okx":
            self.state["health"][source].update(client=OKX_CLIENT,contract_unit=o["meta"]["unit"],
                min_contracts=o["meta"]["minimum"],lot_contracts=o["meta"]["lot"],tier_checked_at=o["meta_t"],
                first_tier=min(o["meta"]["tiers"],key=lambda x:x["max"]))
    def failure(self,source,e):
        prev=self.state["health"].get(source,{})
        code=getattr(e,"code",None);now=time.time()
        endpoint=urllib.parse.urlsplit(getattr(e,"url","") or "").path
        retry_after=now+3600 if code==403 else now+900 if code==429 else 0
        self.state["health"][source]=dict(ok=False,t=now,last_good=prev.get("t") if prev.get("ok") else prev.get("last_good"),
                                          error=(type(e).__name__+": "+str(e))[:180],http_status=code,
                                          endpoint=endpoint or None,retry_after=retry_after)
        if source=="okx": self.state["health"][source]["client"]=OKX_CLIENT
    def can_poll(self,source,now):
        h=self.state["health"].get(source,{})
        # One validation of the corrected client after old anonymous-client 403.
        # Any repeated denial is recorded with the new client, so hourly backoff applies.
        if source=="okx" and h.get("http_status")==403 and "client" not in h: return True
        return now>=h.get("retry_after",0)
    def report(self):
        rows=[]
        for r in self.state["books"]:
            p=r["pos"]
            passed=bool(not r["invalid"] and not r["gaps"] and not p and r["count"]>=960 and r["last"]-r["first"]>=86400
                    and r["closed"]>=20 and r["nav"]>INITIAL and r["mdd"]<=.03)
            basis=r["cash"]+(p["margin"]+p["fee"] if p else 0)
            reconciled=math.isclose(basis,INITIAL+r["realized"],abs_tol=1e-6,rel_tol=0)
            rows.append(dict(source=r["source"],strategy=r["kind"],leverage=r["lev"],
                observations=r["total"],continuous=r["count"],gaps=r["gaps"],trades=r["closed"],wins=r["wins"],
                net=round(r["nav"]-INITIAL,6),realized=round(r["realized"],6),mdd_pct=round(r["mdd"]*100,4),
                open=bool(p),invalid=r["invalid"],blocked=r["blocked"],reconciled=reconciled,forward_gate=passed and reconciled,
                score_eligible=False))
        return dict(model=MODEL,mode="SHADOW_ONLY",health=self.state["health"],fee_assumption=FEE,
                    score_block="round2 not activated; Binance fee/account tier + independent forward validation pending",
                    books=rows)
