"""Henry's two recalled heuristics: independent price-only research, no orders.
Fixed design before data pull: 60 completed UTC days, fixed named basket,
first 40 days exploratory / last 20 validation, no parameter optimization.
News/market-wide coverage not verified; candle opens proxy, not executable fills.
"""
import json, time, urllib.request, urllib.parse, statistics as st
from datetime import datetime,timedelta,timezone
from pathlib import Path
from hashlib import sha256
UTC=timezone.utc;KST=timezone(timedelta(hours=9));H=timedelta(hours=1);DAY=24*H
ASSETS=("BTC","ETH","XRP","SOL","DOGE","ADA","AVAX","LINK","DOT","TRX")
END=datetime(2027,1,1,tzinfo=UTC);START=END-60*DAY
P=Path("henry_reversal_evidence")
def dt(s):return datetime.fromisoformat(s).replace(tzinfo=UTC)
def fetch(m):
    to=END+H; out={};P.mkdir(exist_ok=True)
    for _ in range(10):
        url="https://api.upbit.com/v1/candles/minutes/60?"+urllib.parse.urlencode(dict(market=m,count=200,to=to.isoformat().replace("+00:00","Z")))
        with urllib.request.urlopen(urllib.request.Request(url,headers={"User-Agent":"MAGI-AURORA-PublicDataProbe/1.0","Accept":"application/json"}),timeout=8) as r:
            assert r.status==200;raw=r.read()
        (P/(sha256(raw).hexdigest()+".json")).write_bytes(raw)
        data=json.loads(raw);assert isinstance(data,list) and data
        for z in data:
            t=dt(z["candle_date_time_utc"]);assert z["market"]==m and t<to and z["unit"]==60
            val=(float(z["opening_price"]),float(z["trade_price"]))
            assert min(val)>0
            if t in out:assert out[t]==val
            out[t]=val
        nxt=min(dt(z["candle_date_time_utc"]) for z in data);assert nxt<to
        if nxt<=START-DAY:break
        to=nxt;time.sleep(.30)
    return out
def net(a,b,fee):return (b/a*(1-fee)/(1+fee)-1)*100
def last_day_ret(data,d):
    # Last completed 24h of prices, no current hour or future open.
    a=data.get(d-DAY);b=data.get(d-H)
    if not a or not b:return None
    if not all(d-DAY+i*H in data for i in range(24)):return None
    return (b[1]/a[0]-1)*100
def trade(data,d):
    # Signal at 09 KST after prior day complete. Wait an hour, entry 10 KST.
    t=d+H;stop=d+DAY
    if not all(t+i*H in data for i in range(24)):return None
    entry=data[t][0]
    # Check each CLOSED bar, never intrabar high; exit using next bar's open.
    x=stop;reason="time_exit"
    for i in range(23):
        observed=t+i*H
        if net(entry,data[observed][1],.001)>=.5:
            x=observed+H;reason="rebound";break
    return dict(entry=t,exit=x,gross=(data[x][0]/entry-1)*100,
                net=net(entry,data[x][0],.001),stress=net(entry,data[x][0],.002),reason=reason)
def describe(vals):
    if not vals:return dict(n=0)
    return dict(n=len(vals),mean=st.mean(vals),median=st.median(vals),
                positive=sum(v>0 for v in vals),worst=min(vals),best=max(vals))
def analyze(allm):
    rows=[];tod=[];signals=0;missing=0;condition_days=0
    for i in range(60):
        d=START+i*DAY
        # select exactly one worst relative loser, market median below 0,
        # relative drop >=2 percentage points (fixed).
        prior={m:last_day_ret(z,d) for m,z in allm.items()}
        prior={m:r for m,r in prior.items() if r is not None}
        group="explore40" if i<40 else "validation20"
        if len(prior)>=8:
            median=st.median(prior.values())
            if median<0:
                condition_days+=1
                sym=min(prior,key=prior.get)
                if prior[sym]<=median-2:
                    signals+=1;t=trade(allm[sym],d)
                    if t:
                        bench=[net(z[t["entry"]][0],z[t["exit"]][0],.001) for z in allm.values() if t["entry"] in z and t["exit"] in z]
                        btc=allm["BTC"]
                        rows.append(dict(group=group,date=d.isoformat(),asset=sym,prior=prior[sym],market=median,**t,
                            control=st.mean(bench) if len(bench)>=8 else None,
                            btc=net(btc[t["entry"]][0],btc[t["exit"]][0],.001) if t["entry"] in btc and t["exit"] in btc else None))
                    else:missing+=1
        # Same length paired 8h windows on same KST date: 01-09 vs 12-20.
        # At a fixed 09 KST d, 01 KST starts d-8h; 12 KST starts d+3h.
        a,b,c,f=d-8*H,d,d+3*H,d+11*H
        overnight=[];day=[]
        for z in allm.values():
            if all(k in z for k in (a,b,c,f)):
                overnight.append(net(z[a][0],z[b][0],.001));day.append(net(z[c][0],z[f][0],.001))
        if len(day)>=8:tod.append(dict(group=group,date=d.isoformat(),night=st.mean(overnight),day=st.mean(day),diff=st.mean(overnight)-st.mean(day),n_assets=len(day)))
    out={}
    for group in ("all","explore40","validation20"):
        a=[x for x in rows if group=="all" or x["group"]==group];b=[x for x in tod if group=="all" or x["group"]==group]
        out[group]=dict(reversal=describe([x["net"] for x in a]),stress=describe([x["stress"] for x in a]),rebound=sum(x["reason"]=="rebound" for x in a),
          excess_vs_equal_basket=describe([x["net"]-x["control"] for x in a if x["control"] is not None]),excess_vs_BTC=describe([x["net"]-x["btc"] for x in a if x["btc"] is not None]),
          night=describe([x["night"] for x in b]),day=describe([x["day"] for x in b]),paired_night_minus_day=describe([x["diff"] for x in b]))
    return dict(design="fixed 10 asset basket; not historical index, no news filter; hourly open proxy, not true executable; .1% each and .2% stress; same-duration 8h windows",signals=signals,missing_trades=missing,market_down_days=condition_days,summary=out,rows=rows,tod=tod)
if __name__=="__main__":
    allm={}
    for s in ASSETS:
        try:
            z=fetch("KRW-"+s);allm[s]=z;print("DATA",s,len(z),min(z),max(z),flush=True)
        except Exception as e:print("DATA_ERROR",s,type(e).__name__,str(e),flush=True)
        time.sleep(.30)
    assert len(allm)>=8 and "BTC" in allm
    report=analyze(allm);P.mkdir(exist_ok=True)
    (P/"result.json").write_text(json.dumps(report,default=str,indent=2))
    print("RESULT",json.dumps({k:v for k,v in report.items() if k not in ("rows","tod")},default=str),flush=True)
