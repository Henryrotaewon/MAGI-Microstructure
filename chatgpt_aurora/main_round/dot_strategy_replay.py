"""Research-only Upbit hourly candle replay; no exchange order routes or score.

Decision uses completed bar history with an extra one-hour data lag, simulated open with explicitly
assumed adverse price impact and host fee/extra. Not a live book fill. Strategies
are fixed before downloading the data. Each 7-day holdout resets KRW 5M.
"""
import argparse,base64,gzip,json
from datetime import datetime,timedelta,timezone
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path
from urllib.request import build_opener,Request
from urllib.parse import urlencode
from preflight import SEED_KRW,ZERO,require,dec
from dot_public_capture import NoRedirect
from dot_public_upbit import payload,millis,utc_candle
from readiness_v2 import canonical

MARKETS=("KRW-BTC","KRW-ETH","KRW-SOL")
HOUR=timedelta(hours=1)
WINDOW=168
WARMUP=48
FEE_EXTRA=D(".001")
PRICE_IMPACT=D(".001")
POSITION_CAP=D(".2")
STRATEGIES=("cash","btc_hold","trend","reversion")
SOURCE="https://docs.upbit.com/kr/reference/list-candles-minutes"

def parse(raw,market,cutoff):
    result=[]
    for row in payload(raw):
        require(row["market"]==market,"wrong market")
        t=utc_candle(row["candle_date_time_utc"])
        require(t==t.replace(minute=0,second=0,microsecond=0) and t+HOUR<=cutoff,"incomplete or misaligned candle")
        # API timestamp is the last tick's storage time, not necessarily its
        # execution time. Live inspection found +13..48ms on five historical
        # BTC bars. This RESEARCH-only allowance is paired with one full
        # extra hour of decision delay; strict live FX/book parsers stay unchanged.
        require(t<=millis(row["timestamp"])<=t+HOUR+timedelta(seconds=1),"storage timestamp outside research allowance")
        o,h,l,c=(dec(row[k],positive=True) for k in ("opening_price","high_price","low_price","trade_price"))
        v=dec(row["candle_acc_trade_volume"],positive=True)
        require(l<=min(o,c)<=max(o,c)<=h,"invalid OHLC")
        result.append((t,o,h,l,c,v))
    result.sort(key=lambda x:x[0])
    require(len({x[0] for x in result})==len(result),"duplicate timestamp")
    return result

def fetch(root,cutoff):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    manifest=[]
    for m in MARKETS:
        end=cutoff
        for page in range(2):
            # Explicit end avoids current partial or cross-market sampling drift.
            url="https://api.upbit.com/v1/candles/minutes/60?"+urlencode({"market":m,"count":200,"to":end.isoformat()})
            sent=datetime.now(timezone.utc)
            with build_opener(NoRedirect).open(Request(url,headers={"Accept":"application/json"}),timeout=10) as r:
                raw=r.read(1024*1024+1);status=r.status
            got=datetime.now(timezone.utc)
            require(status==200 and len(raw)<=1024*1024,"bad response")
            candles=parse(raw,m,end)
            require(len(candles)==200,"incomplete source page")
            name=m+"-"+str(page)+".json.gz.b64"
            body=base64.b64encode(gzip.compress(raw,mtime=0)).decode()
            (root/name).write_text(body)
            manifest.append(dict(market=m,page=page,cutoff=end.isoformat(),requested=sent.isoformat(),
                                 received=got.isoformat(),status=status,url=url,file=name,raw_sha256=sha256(raw).hexdigest()))
            end=candles[0][0]
            print(m,page,candles[0][0],candles[-1][0],flush=True)
    meta=dict(cutoff=cutoff.isoformat(),source=SOURCE,pages=manifest,score_eligible=False)
    (root/"manifest.json").write_text(json.dumps(meta,indent=2)+"\n")

def load(root):
    root=Path(root);meta=json.loads((root/"manifest.json").read_text())
    cutoff=datetime.fromisoformat(meta["cutoff"])
    series={m:[] for m in MARKETS}
    require(len(meta["pages"])==len(MARKETS)*2,"missing page")
    seen=set()
    for p in meta["pages"]:
        key=p["market"],p["page"]
        require(key not in seen and key[0] in MARKETS and key[1] in (0,1),"unexpected page")
        seen.add(key)
        require(p["file"]==key[0]+"-"+str(key[1])+".json.gz.b64","unexpected evidence file")
        page_cutoff=datetime.fromisoformat(p["cutoff"])
        sent,received=map(datetime.fromisoformat,(p["requested"],p["received"]))
        expected_url="https://api.upbit.com/v1/candles/minutes/60?"+urlencode(
            {"market":key[0],"count":200,"to":page_cutoff.isoformat()})
        require(p["url"]==expected_url and page_cutoff<=cutoff<=sent<=received,"wrong source/clock evidence")
        raw=gzip.decompress(base64.b64decode((root/p["file"]).read_text(),validate=True))
        require(sha256(raw).hexdigest()==p["raw_sha256"] and p["status"]==200,"raw evidence altered")
        rows=parse(raw,key[0],datetime.fromisoformat(p["cutoff"]))
        require(len(rows)==200,"missing rows")
        series[key[0]]+=rows
    times=None
    for m,rows in series.items():
        rows.sort(key=lambda x:x[0]);ts=[x[0] for x in rows]
        require(len(rows)==400 and all(b-a==HOUR for a,b in zip(ts,ts[1:])) and ts[-1]+HOUR==cutoff,"gapped or stale series")
        require(times is None or times==ts,"misaligned cross-market sample")
        times=ts
    return times,series

def avg(xs):return sum(xs,ZERO)/len(xs)
def change(a,b):return a/b-1

def signal(strategy,history,position=None):
    """History includes only bars known at the decision instant; never current open."""
    require(strategy in STRATEGIES and len(history["KRW-BTC"])>=25,"warmup missing")
    btc=[x[4] for x in history["KRW-BTC"]]
    risk_on=btc[-1]>avg(btc[-24:]) and change(btc[-1],btc[-7])>0
    range_ok=change(btc[-1],btc[-25])>D("-.02") and btc[-1]>avg(btc[-24:])*D(".985")
    if position:
        m,entry,age=position
        closes=[x[4] for x in history[m]];ret=change(closes[-1],entry)
        if strategy=="trend":
            if ret<=D("-.02") or ret>=D(".04") or age>=24 or not risk_on or closes[-1]<avg(closes[-6:]):
                return "exit",m
        if strategy=="reversion":
            if ret<=D("-.018") or ret>=D(".008") or age>=12 or not range_ok:return "exit",m
        return "hold",m
    if strategy=="cash":return "hold",None
    if strategy=="btc_hold":return "entry","KRW-BTC"
    choices=[]
    for m,rows in history.items():
        c=[x[4] for x in rows];momentum=change(c[-1],c[-7])
        if strategy=="trend" and risk_on and c[-1]>max(x[2] for x in rows[-13:-1]) and momentum>D(".008") and rows[-1][5]>=avg([x[5] for x in rows[-13:-1]]):
            choices.append((momentum,m))
        if strategy=="reversion" and range_ok and momentum<D("-.015") and c[-1]>c[-2]:
            choices.append((-momentum,m))
    return ("entry",max(choices)[1]) if choices else ("hold",None)

def replay(times,series,start,end,strategy,impact=PRICE_IMPACT,*,decision=signal):
    require(start>=WARMUP and end-start==WINDOW,"invalid holdout")
    cash=SEED_KRW;holding=None;qty=ZERO;entry=ZERO;entry_cost=ZERO;entry_i=0
    peak=SEED_KRW;draw=ZERO;trades=[];closed=0;wins=0
    def mark(i):
        return cash if not holding else cash+qty*series[holding][i][4]*(1-impact)*(1-FEE_EXTRA)
    for i in range(start,end):
        hist={m:series[m][:i-1] for m in MARKETS}
        pos=(holding,entry,i-entry_i) if holding else None
        action,m=decision(strategy,hist,pos)
        if action=="exit":
            price=series[m][i][1]*(1-impact)
            gross=qty*price;net=gross*(1-FEE_EXTRA);pnl=net-entry_cost
            cash+=net;closed+=1;wins+=int(pnl>0)
            trades.append(dict(at=times[i],action="exit",market=m,price=price,qty=qty,pnl=pnl))
            holding=None;qty=ZERO
        elif action=="entry" and not holding:
            price=series[m][i][1]*(1+impact)
            budget=cash*POSITION_CAP
            require(budget>=D("5000"),"research minimum capital")
            qty=budget/(price*(1+FEE_EXTRA));entry=price;entry_cost=budget;cash-=budget
            holding=m;entry_i=i
            trades.append(dict(at=times[i],action="entry",market=m,price=price,qty=qty))
        nav=mark(i);peak=max(peak,nav);draw=max(draw,(peak-nav)/peak)
    if holding:
        # Hypothetical forced final liquidation at last bar close, with adverse impact.
        price=series[holding][end-1][4]*(1-impact)
        net=qty*price*(1-FEE_EXTRA);pnl=net-entry_cost;cash+=net
        closed+=1;wins+=int(pnl>0)
        trades.append(dict(at=times[end-1]+HOUR,action="end_liquidation_proxy",market=holding,price=price,qty=qty,pnl=pnl))
        peak=max(peak,cash);draw=max(draw,(peak-cash)/peak)
    return dict(strategy=strategy,start=times[start],end=times[end-1]+HOUR,nav=cash,
                return_pct=(cash/SEED_KRW-1)*100,mdd_pct=draw*100,closed=closed,wins=wins,trades=trades,
                impact_per_side=impact,official_score=False)

def evaluate(root):
    times,series=load(root);end=len(times);start=end-2*WINDOW
    require(start>=WARMUP,"warmup missing")
    results=[replay(times,series,a,a+WINDOW,s,p) for a in (start,start+WINDOW) for s in STRATEGIES for p in (PRICE_IMPACT,D(".002"))]
    # Promotion additionally requires an actual future public-orderbook forward run.
    qualifying=[]
    for s in ("trend","reversion"):
        x=[r for r in results if r["strategy"]==s]
        if all(r["return_pct"]>0 and r["mdd_pct"]<=3 and r["closed"]>=4 for r in x):qualifying.append(s)
    return dict(mode="HISTORICAL_RESEARCH_ONLY",score_eligible=False,forward_verified=False,
                qualifying_for_future_shadow_only=qualifying,results=results)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root");p.add_argument("--fetch",action="store_true");args=p.parse_args()
    if args.fetch:
        cutoff=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
        fetch(args.root,cutoff)
    print(canonical(evaluate(args.root)))
