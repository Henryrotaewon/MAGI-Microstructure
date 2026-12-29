"""Prespecified 15-minute spot research. Two independent 7-day holdouts;
raw public candles, no real orders, all simulated fills cost-stressed.
Never promote from a single sample. One complete extra bar decision lag.
"""
import argparse,base64,gzip,json
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener,Request
from preflight import require,dec,SEED_KRW,ZERO
from readiness_v2 import canonical
from dot_strategy_replay import MARKETS,avg,change,FEE_EXTRA,POSITION_CAP
from dot_public_capture import NoRedirect
from dot_public_upbit import payload,millis,utc_candle

STEP=timedelta(minutes=15); WINDOW=672; PAGES=8
NAME="intraday_volume_breakout"
SOURCE="https://docs.upbit.com/kr/reference/list-candles-minutes"
CUTOFF=datetime(2026,11,25,20,tzinfo=timezone.utc)

def parse(raw,market,cutoff):
    out=[]
    for row in payload(raw):
        t=utc_candle(row["candle_date_time_utc"])
        require(row["market"]==market and t.minute%15==0 and t.second==0
                and t.microsecond==0 and t+STEP<=cutoff,"bad candle clock/market")
        require(t<=millis(row["timestamp"])<=t+STEP+timedelta(seconds=1),"bad storage clock")
        o,h,l,c=(dec(row[k],positive=True) for k in ("opening_price","high_price","low_price","trade_price"))
        v=dec(row["candle_acc_trade_volume"],positive=True)
        require(l<=min(o,c)<=max(o,c)<=h,"bad OHLC")
        out.append((t,o,h,l,c,v))
    out.sort(key=lambda x:x[0]);require(len(out)==200 and len({x[0] for x in out})==200,"incomplete page")
    return out

def url(m,t):return "https://api.upbit.com/v1/candles/minutes/15?"+urlencode({"market":m,"count":200,"to":t.isoformat()})

def fetch(root):
    root=Path(root);root.mkdir(parents=True,exist_ok=False)
    pages=[]
    for m in MARKETS:
        end=CUTOFF
        for page in range(PAGES):
            u=url(m,end);sent=datetime.now(timezone.utc)
            with build_opener(NoRedirect).open(Request(u,headers={"Accept":"application/json"}),timeout=10) as r:
                raw=r.read(1024*1024+1);status=r.status
            got=datetime.now(timezone.utc)
            require(status==200 and len(raw)<=1024*1024,"bad source response")
            candles=parse(raw,m,end)
            name=f"{m}-{page}.json.gz.b64"
            (root/name).write_text(base64.b64encode(gzip.compress(raw,mtime=0)).decode())
            pages.append(dict(market=m,page=page,cutoff=end.isoformat(),requested=sent.isoformat(),
                              received=got.isoformat(),status=status,url=u,file=name,raw_sha256=sha256(raw).hexdigest()))
            end=candles[0][0]
            print(m,page,end.isoformat(),flush=True)
    (root/"manifest.json").write_text(canonical(dict(cutoff=CUTOFF,source=SOURCE,pages=pages,
            code_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),score_eligible=False))+"\n")

def load(root):
    root=Path(root);meta=json.loads((root/"manifest.json").read_text())
    require(datetime.fromisoformat(meta["cutoff"])==CUTOFF and len(meta["pages"])==PAGES*len(MARKETS)
            and meta["code_sha256"]==sha256(Path(__file__).read_bytes()).hexdigest(),"manifest mismatch")
    data={m:[] for m in MARKETS};seen=set()
    for p in meta["pages"]:
        m,i=p["market"],p["page"];key=m,i
        end=datetime.fromisoformat(p["cutoff"]);sent,got=map(datetime.fromisoformat,(p["requested"],p["received"]))
        require(m in MARKETS and 0<=i<PAGES and key not in seen and p["status"]==200
                and p["file"]==f"{m}-{i}.json.gz.b64" and p["url"]==url(m,end)
                and end<=CUTOFF<=sent<=got,"bad source record")
        raw=gzip.decompress(base64.b64decode((root/p["file"]).read_text(),validate=True))
        require(sha256(raw).hexdigest()==p["raw_sha256"],"raw hash mismatch")
        data[m]+=parse(raw,m,end);seen.add(key)
    times=None
    for m,rows in data.items():
        rows.sort();ts=[r[0] for r in rows]
        require(len(ts)==PAGES*200 and ts[-1]+STEP==CUTOFF and all(b-a==STEP for a,b in zip(ts,ts[1:])),"gapped data")
        require(times is None or ts==times,"unaligned markets");times=ts
    return times,data

def signal(history,position):
    """15m: BTC trend filter; 4h relative strength plus 2h breakout and vol.
    Position exit at observed delayed closes only; no intrabar stop claim."""
    require(all(len(rows)>=97 for rows in history.values()),"warmup missing")
    c={m:[r[4] for r in rows] for m,rows in history.items()}
    btc=c["KRW-BTC"];risk=btc[-1]>avg(btc[-96:]) and change(btc[-1],btc[-17])>0
    if position:
        m,entry,age=position;v=c[m];ret=change(v[-1],entry)
        if not risk or ret<=D("-.012") or ret>=D(".024") or age>=16 or v[-1]<avg(v[-8:]):
            return "exit",m
        return "hold",m
    picks=[]
    for m,rows in history.items():
        mom=change(c[m][-1],c[m][-17])
        if risk and mom>D(".006") and c[m][-1]>max(r[2] for r in rows[-9:-1]) and rows[-1][5]>=avg([r[5] for r in rows[-17:-1]])*D("1.25"):
            picks.append((mom,m))
    return ("entry",max(picks)[1]) if picks else ("hold",None)

def replay(times,data,a,b,strategy,impact):
    cash=SEED_KRW;qty=ZERO;held=None;entry=ZERO;cost=ZERO;age0=0;peak=cash;draw=ZERO
    closed=0;trades=[]
    for i in range(a,b):
        hist={m:data[m][:i-1] for m in MARKETS}
        action,m=signal(hist,(held,entry,i-age0) if held else None) if strategy==NAME else (("entry","KRW-BTC") if i==a and strategy=="btc_hold" else ("hold",None))
        if action=="entry" and held is None:
            entry=data[m][i][1]*(1+impact);cost=cash*POSITION_CAP;qty=cost/(entry*(1+FEE_EXTRA));cash-=cost
            held=m;age0=i;trades.append(dict(at=times[i],action="entry",market=m,price=entry,qty=qty))
        elif action=="exit":
            require(m==held,"exit mismatch");price=data[m][i][1]*(1-impact);net=qty*price*(1-FEE_EXTRA)
            cash+=net;closed+=1;trades.append(dict(at=times[i],action="exit",market=m,pnl=net-cost));held=None;qty=ZERO
        nav=cash if held is None else cash+qty*data[held][i][4]*(1-impact)*(1-FEE_EXTRA)
        peak=max(peak,nav);draw=max(draw,(peak-nav)/peak)
    if held:
        net=qty*data[held][b-1][4]*(1-impact)*(1-FEE_EXTRA);cash+=net;closed+=1
        trades.append(dict(at=times[b-1]+STEP,action="end_liquidation_proxy",market=held,pnl=net-cost))
        peak=max(peak,cash);draw=max(draw,(peak-cash)/peak)
    return dict(strategy=strategy,start=times[a],end=times[b-1]+STEP,return_pct=(cash/SEED_KRW-1)*100,
                mdd_pct=draw*100,closed=closed,impact_per_side=impact,trades=trades,official_score=False)

def evaluate(root):
    t,d=load(root);end=len(t)
    out=[replay(t,d,a,a+WINDOW,s,i) for a in (end-2*WINDOW,end-WINDOW)
         for s in (NAME,"btc_hold","cash") for i in (D(".001"),D(".002"))]
    cand=[x for x in out if x["strategy"]==NAME];bench=[x for x in out if x["strategy"]=="btc_hold"]
    qualified=all(x["return_pct"]>0 and x["mdd_pct"]<=3 and x["closed"]>=4 and x["return_pct"]>=y["return_pct"]
                  for x,y in zip(cand,bench))
    return dict(score_eligible=False,mode="independent_15m_research",qualifies_for_forward_only=qualified,results=out)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--fetch",action="store_true")
    a=p.parse_args()
    if a.fetch:fetch(a.root)
    print(canonical(evaluate(a.root)))
