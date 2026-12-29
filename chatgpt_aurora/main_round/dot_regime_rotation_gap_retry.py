"""Independent low-turnover spot research; fixed before public data download.
Coverage-only retry: end immediately before first missing hour; no prior performance computed.
Six preselected liquid KRW markets, two nonoverlapping 7-day holdouts, 40%
single-position cap and spread/impact stress. No actual orders or score.
"""
import argparse,base64,gzip,json
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener,Request
from preflight import require,SEED_KRW,ZERO
from readiness_v2 import canonical
from dot_strategy_replay import parse,HOUR,WINDOW,avg,change,FEE_EXTRA,SOURCE
from dot_public_capture import NoRedirect

MARKETS=("KRW-BTC","KRW-ETH","KRW-SOL","KRW-XRP","KRW-ADA","KRW-DOGE")
CUTOFF=datetime(2026,11,8,17,tzinfo=timezone.utc)  # first missing hour, data quality only
NAME="low_turnover_regime_rotation"
CAP=D(".4")

def url(m,t):return "https://api.upbit.com/v1/candles/minutes/60?"+urlencode({"market":m,"count":200,"to":t.isoformat()})

def fetch(root):
    root=Path(root);root.mkdir(parents=True,exist_ok=False);pages=[]
    for m in MARKETS:
        end=CUTOFF
        for page in range(2):
            u=url(m,end);sent=datetime.now(timezone.utc)
            with build_opener(NoRedirect).open(Request(u,headers={"Accept":"application/json"}),timeout=10) as r:
                raw=r.read(1024*1024+1);status=r.status
            got=datetime.now(timezone.utc);require(status==200 and len(raw)<=1024*1024,"bad source")
            rows=parse(raw,m,end);require(len(rows)==200,"incomplete page")
            name=f"{m}-{page}.json.gz.b64"
            (root/name).write_text(base64.b64encode(gzip.compress(raw,mtime=0)).decode())
            pages.append(dict(market=m,page=page,cutoff=end.isoformat(),requested=sent.isoformat(),
                       received=got.isoformat(),status=status,url=u,file=name,raw_sha256=sha256(raw).hexdigest()))
            end=rows[0][0];print(m,page,flush=True)
    (root/"manifest.json").write_text(canonical(dict(cutoff=CUTOFF,source=SOURCE,pages=pages,
                    code_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),score_eligible=False))+"\n")

def load(root):
    root=Path(root);meta=json.loads((root/"manifest.json").read_text())
    require(datetime.fromisoformat(meta["cutoff"])==CUTOFF and len(meta["pages"])==len(MARKETS)*2
        and meta["code_sha256"]==sha256(Path(__file__).read_bytes()).hexdigest(),"manifest mismatch")
    series={m:[] for m in MARKETS};seen=set()
    for p in meta["pages"]:
        m,i=p["market"],p["page"];key=m,i
        end=datetime.fromisoformat(p["cutoff"]);sent,got=map(datetime.fromisoformat,(p["requested"],p["received"]))
        require(m in MARKETS and i in (0,1) and key not in seen and p["status"]==200 and
          p["file"]==f"{m}-{i}.json.gz.b64" and p["url"]==url(m,end) and end<=CUTOFF<=sent<=got,"bad page")
        raw=gzip.decompress(base64.b64decode((root/p["file"]).read_text(),validate=True))
        require(sha256(raw).hexdigest()==p["raw_sha256"],"raw hash mismatch")
        rows=parse(raw,m,end);require(len(rows)==200,"incomplete page")
        series[m]+=rows;seen.add(key)
    times=None
    for m,rows in series.items():
        rows.sort();ts=[r[0] for r in rows]
        require(len(ts)==400 and ts[-1]+HOUR==CUTOFF and all(b-a==HOUR for a,b in zip(ts,ts[1:])),"gapped data")
        require(times is None or ts==times,"unaligned markets");times=ts
    return times,series

def decision(history,pos,when):
    """Known bars only, evaluate entry/reselection every six hours.
    Broad risk-on and positive 24h momentum; reward return per average range.
    Risk exits are delayed-close observations, not simulated intrabar stops."""
    require(set(history)==set(MARKETS) and all(len(r)>=49 for r in history.values()),"warmup missing")
    c={m:[r[4] for r in rows] for m,rows in history.items()}
    r24={m:change(v[-1],v[-25]) for m,v in c.items()}
    btc=c["KRW-BTC"];risk=btc[-1]>avg(btc[-48:]) and r24["KRW-BTC"]>0 and sum(x>0 for x in r24.values())>=4
    ranges={m:avg([(r[2]-r[3])/r[4] for r in rows[-24:]]) for m,rows in history.items()}
    rank=sorted(MARKETS,key=lambda m:(r24[m]/max(ranges[m],D(".001")),m),reverse=True)
    check=when.hour%6==0
    if pos:
        m,entry,age=pos;ret=change(c[m][-1],entry)
        if ret<=D("-.035") or not risk or age>=48 or (check and m not in rank[:2]):
            return "exit",m
        return "hold",m
    if not check or not risk:return "hold",None
    m=rank[0]
    return ("entry",m) if r24[m]>D(".01") and c[m][-1]>avg(c[m][-24:]) else ("hold",None)

def replay(times,series,a,b,strategy,impact):
    require(a>=64 and b-a==WINDOW,"invalid holdout")
    cash=SEED_KRW;held=None;qty=ZERO;entry=ZERO;cost=ZERO;age0=0;peak=cash;draw=ZERO;closed=0;trades=[]
    for i in range(a,b):
        hist={m:series[m][:i-1] for m in MARKETS}
        action,m=decision(hist,(held,entry,i-age0) if held else None,times[i]) if strategy==NAME else (("entry","KRW-BTC") if i==a and strategy=="btc_hold" else ("hold",None))
        if action=="entry" and held is None:
            entry=series[m][i][1]*(1+impact);cost=cash*CAP;qty=cost/(entry*(1+FEE_EXTRA));cash-=cost
            held=m;age0=i;trades.append(dict(at=times[i],action="entry",market=m,price=entry,qty=qty))
        elif action=="exit":
            require(m==held,"exit mismatch");price=series[m][i][1]*(1-impact);net=qty*price*(1-FEE_EXTRA)
            cash+=net;closed+=1;trades.append(dict(at=times[i],action="exit",market=m,pnl=net-cost));held=None;qty=ZERO
        nav=cash if held is None else cash+qty*series[held][i][4]*(1-impact)*(1-FEE_EXTRA)
        peak=max(peak,nav);draw=max(draw,(peak-nav)/peak)
    if held:
        net=qty*series[held][b-1][4]*(1-impact)*(1-FEE_EXTRA);cash+=net;closed+=1
        trades.append(dict(at=times[b-1]+HOUR,action="end_liquidation_proxy",market=held,pnl=net-cost))
        peak=max(peak,cash);draw=max(draw,(peak-cash)/peak)
    return dict(strategy=strategy,start=times[a],end=times[b-1]+HOUR,return_pct=(cash/SEED_KRW-1)*100,
                mdd_pct=draw*100,closed=closed,impact_per_side=impact,trades=trades,official_score=False)

def evaluate(root):
    t,d=load(root);end=len(t)
    out=[replay(t,d,a,a+WINDOW,s,i) for a in (end-2*WINDOW,end-WINDOW)
         for s in (NAME,"btc_hold","cash") for i in (D(".001"),D(".002"))]
    cand=[x for x in out if x["strategy"]==NAME];bench=[x for x in out if x["strategy"]=="btc_hold"]
    qualified=all(x["return_pct"]>0 and x["mdd_pct"]<=4 and x["closed"]>=2 and x["return_pct"]>=y["return_pct"]
                  for x,y in zip(cand,bench))
    return dict(score_eligible=False,mode="independent_low_turnover_research",qualifies_for_forward_only=qualified,results=out)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--fetch",action="store_true")
    a=p.parse_args()
    if a.fetch:fetch(a.root)
    print(canonical(evaluate(a.root)))
