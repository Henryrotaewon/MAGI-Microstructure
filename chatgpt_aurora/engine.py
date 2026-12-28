"""CHATGPT-AURORA, seven-day paper-only spot entrant. No private routes."""
import concurrent.futures, json, math, os, statistics, threading, time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

NAME="CHATGPT-AURORA"
START_KRW=5_000_000.0
TARGET_KRW=10_000_000.0
WINDOW=7*86400
POLL=30
FEES={"upbit":.0005,"bithumb":.0025,"binance":.001}
QUOTES={"upbit":"KRW","bithumb":"KRW","binance":"USDT"}
SLIP=.0005
MAX_POS=.45
RISK=.0175
STRATEGY_VERSION="1.3.0"
# Preserve the original state schema; risk brake is latched by recorded MDD.
BRAKE_MDD=.08
BRAKE_MAX_POS=.25
BRAKE_RISK=.010
EXCLUDE={"USDT","USDC","DAI","FDUSD","TUSD","USDP","BUSD","USD1","USDE","EURC","USTC","RLUSD","PYUSD","USDS","USDD","EURI","FRAX","EUR","USD","KRW"}
DATA=Path(os.getenv("AURORA_DATA","/data"))
LOCK=threading.RLock()
STATE={}
FILE=DATA/"aurora_state.json"

def stamp(t): return datetime.fromtimestamp(t,timezone.utc).isoformat()
def good(x): return isinstance(x,(int,float)) and math.isfinite(x) and x>0
def save():
    tmp=FILE.with_suffix(".tmp")
    with tmp.open("w") as f:
        json.dump(STATE,f,allow_nan=False,separators=(",",":"))
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp,FILE)

def exchange(v):
    import ccxt
    e=getattr(ccxt,v)({"enableRateLimit":True,"timeout":10000,"options":{"defaultType":"spot"}})
    if v=="binance":
        e.urls["api"]["public"]="https://data-api.binance.vision/api/v3"
        e.options["fetchMarkets"]={"types":["spot"]}; e.has["fetchCurrencies"]=False
    return e

def turnover(t):
    if good(t.get("quoteVolume")): return t["quoteVolume"]
    if good(t.get("baseVolume")) and good(t.get("last")): return t["baseVolume"]*t["last"]
    return 0

def closed(rows,now_ms):
    b=sorted((r for r in rows if len(r)>=6 and r[0]+60000<=now_ms),key=lambda x:x[0])[-40:]
    if len(b)<32 or now_ms-b[-1][0]-60000>125000: return []
    if any(y[0]-x[0]!=60000 for x,y in zip(b,b[1:])): return []
    if any(not all(good(x) for x in r[1:5]) or not isinstance(r[5],(int,float)) or not math.isfinite(r[5]) or r[5]<0 for r in b): return []
    return b

def ret(rows,n): return rows[-1][4]/rows[-1-n][4]-1
def features(rows,btc):
    if not rows or not btc: return None
    p=rows[-1][4]; level=max(r[2] for r in rows[-13:-1])
    vb=statistics.median(r[5] for r in rows[-28:-3])
    vr=statistics.mean(r[5] for r in rows[-3:])/vb if vb>0 else 0
    r5,r15=ret(rows,5),ret(rows,15); br=ret(btc,5)
    # Breakout after multi-minute confirmation; no top-tick chase or entries into BTC crash.
    if not (.008<=r5<=.06 and .012<=r15<=.15 and r5-br>=.008 and vr>=2 and level<p<=level*1.015 and ret(btc,15)>-.015): return None
    if rows[-1][4]<=rows[-2][4] or rows[-2][4]<=rows[-3][4]: return None
    # Tail capture with volatility-aware stop, no fixed profit target.
    atr=statistics.mean((r[2]-r[3])/r[4] for r in rows[-15:])
    stop=max(.025,min(.045,atr*3))
    return {"score":r5-br+min(vr,5)*.004,"stop":stop,"close":p,"level":level,"bar":rows[-1][0]}

def pause_until(s):
    last=s["trades"][-3:]
    if len(last)==3 and all(t["proceeds"] < t["cost"] for t in last):
        return last[-1]["exit"]+3600
    return 0

def confirmed(rows,btc):
    # Signal on the prior closed minute; require a retest on the next.
    if len(rows)<33 or len(btc)<33 or rows[-1][0]!=btc[-1][0]: return None
    f=features(rows[:-1],btc[:-1])
    if not f or ret(btc,15)<0: return None
    bar=rows[-1]; level=f["level"]
    if not (level*.997 <= bar[3] <= level*1.004 and
            level < bar[4] <= level*1.012 and bar[4] > bar[1]): return None
    return dict(f,bar=bar[0],close=bar[4])

def fresh_book(ex,sym):
    t=time.time(); b=ex.fetch_order_book(sym,limit=20) if ex.id=="binance" else ex.fetch_order_book(sym)
    now=time.time()
    if now-t>8: raise ValueError("slow book")
    ts=b.get("timestamp")
    if ts and (now*1000-ts>15000 or ts>now*1000+5000): raise ValueError("stale venue book")
    bids,asks=b.get("bids") or [],b.get("asks") or []
    if not bids or not asks or not good(bids[0][0]) or not good(asks[0][0]) or bids[0][0]>=asks[0][0]: raise ValueError("bad book")
    b["_receipt"]=now
    return b

def walk(b,side,amount):
    # Cap paper participation at 10% of displayed quantity per level.
    remain=amount; q=c=0.0
    for row in b.get("asks" if side=="buy" else "bids",[]):
        if len(row)<2 or not good(row[0]) or not good(row[1]): continue
        p,d=row[:2]; x=min(d*.10,remain/p if side=="buy" else remain)
        q+=x; c+=x*p; remain-=x*p if side=="buy" else x
        if remain<=max(1e-9*amount,1e-10): break
    return (q,c) if q>0 and remain<=max(amount*1e-9,1e-10) else None

def value(p,b,fee):
    f=walk(b,"sell",p["qty"])
    return f[1]*(1-SLIP)*(1-fee) if f else None

def sleeve_nav(s): return s["cash"]+sum(p["mark"] for p in s["positions"].values())

def fresh(s,now):
    return now-s["last_feed"]<=120 and all(now-p["mark_at"]<=120 for p in s["positions"].values())

def risk_limits():
    if STATE.get("mdd",0.)>=BRAKE_MDD:
        return BRAKE_MAX_POS,BRAKE_RISK
    return MAX_POS,RISK

def trade_summary(s):
    trades=s["trades"]
    groups={}
    for t in trades:
        pnl=(t["proceeds"]-t["cost"])*s["fx"]
        g=groups.setdefault(t["reason"],{"count":0,"net_pnl_krw":0.})
        g["count"]+=1
        g["net_pnl_krw"]+=pnl
    for g in groups.values(): g["net_pnl_krw"]=round(g["net_pnl_krw"],2)
    pnl=[(t["proceeds"]-t["cost"])*s["fx"] for t in trades]
    return {"closed":len(trades),"wins":sum(x>0 for x in pnl),"net_realized_krw":round(sum(pnl),2),
            "recent_10_net_krw":round(sum(pnl[-10:]),2),"exit_reasons":groups}

def snapshot(now):
    holdings=[]; total=0.; cash=0.; stale=[]
    for v,s in STATE["sleeves"].items():
        fx=s["fx"]; total+=sleeve_nav(s)*fx; cash+=s["cash"]*fx
        if not fresh(s,now): stale.append(v)
        for sym,p in s["positions"].items():
            holdings.append({"venue":v,"symbol":sym,"value_krw":round(p["mark"]*fx,2),
                             "entry_krw":round(p["cost"]*fx,2),"return_pct":round((p["mark"]/p["cost"]-1)*100,3),"marked_at":stamp(p["mark_at"])})
    for h in holdings: h["weight_pct"]=round(h["value_krw"]/total*100,3) if total>0 else 0
    return {"name":NAME,"mode":"PAPER_ONLY","version":STRATEGY_VERSION,"state_schema":STATE["version"],"risk_brake":{"active":STATE["mdd"]>=BRAKE_MDD,"max_pos_per_sleeve":risk_limits()[0],"risk_per_trade":risk_limits()[1]},"start":stamp(STATE["start"]),
            "end":stamp(STATE["start"]+WINDOW),"asof":stamp(now),"initial_krw":START_KRW,
            "nav_krw":round(total,2),"net_return_pct":round((total/START_KRW-1)*100,4),
            "cash_krw":round(cash,2),"cash_weight_pct":round(cash/total*100,3) if total>0 else 0,
            "holdings":holdings,"valid":not stale,"stale_venues":stale,"terminal":STATE.get("terminal"),
            "trades":sum(len(s["trades"]) for s in STATE["sleeves"].values()),
            "mdd_pct":round(STATE["mdd"]*100,3),"fx_krw_usdt_fixed":STATE["fx"],
            "venues":{v:{"cycles":s["cycles"],"errors":s["errors"],"last_error":s["last_error"],"candidate_count":s["candidates"],"signals":s["signals"],"rejected":s["rejects"],"pause_until":stamp(pause_until(s)) if pause_until(s)>now else None,"trade_summary":trade_summary(s)} for v,s in STATE["sleeves"].items()},
            "bithumb_policy":policy_report(STATE["bithumb_policy_v13"]) if "bithumb_policy_v13" in STATE else None,
            "strategy":"Upbit/Binance v1.2 retest; Bithumb cost-adjusted forward shadow with automatic limited pilot; existing exits and MDD caps; 10% displayed-depth paper fills."}

def audit(now,snap):
    """Read-only reconciliation of the scored ledger; never repairs or resets it."""
    failures=[]; drift={}
    for v,s in STATE["sleeves"].items():
        fx=s["fx"]
        expected=START_KRW/3+sum((t["proceeds"]-t["cost"])*fx for t in s["trades"])
        actual=(s["cash"]+sum(p["cost"] for p in s["positions"].values()))*fx
        drift[v]=round(actual-expected,6)
        if not math.isfinite(actual) or abs(actual-expected)>.1: failures.append(v+":cost_basis_drift")
        if s["cash"]<-1e-6 or any(not good(p["qty"]) or not good(p["cost"]) or not good(p["mark"]) for p in s["positions"].values()):
            failures.append(v+":negative_or_invalid_inventory")
    if not snap["valid"]: failures.append("stale_valuation")
    if abs(snap["nav_krw"]-snap["cash_krw"]-sum(h["value_krw"] for h in snap["holdings"]))>.1:
        failures.append("nav_components")
    if abs(snap["net_return_pct"]-(snap["nav_krw"]/START_KRW-1)*100)>.00006:
        failures.append("return_mismatch")
    return dict(asof=stamp(now),ok=not failures,failures=failures,drift_krw=drift,
                trades=snap["trades"],nav_krw=snap["nav_krw"],start=snap["start"],read_only=True)

def update_terminal(now):
    if STATE.get("terminal") and STATE.get("final_snapshot"): return STATE["final_snapshot"]
    snap=snapshot(now)
    if snap["valid"]:
        nav=snap["nav_krw"]; STATE["peak"]=max(STATE["peak"],nav)
        STATE["mdd"]=max(STATE["mdd"],1-nav/STATE["peak"])
        if now<=STATE["start"]+WINDOW and nav>=TARGET_KRW:
            STATE["terminal"]={"reason":"TARGET_REACHED","at":stamp(now),"nav_krw":nav}
        elif nav<=0: STATE["terminal"]={"reason":"ELIMINATED","at":stamp(now),"nav_krw":nav}
    if now>=STATE["start"]+WINDOW and not STATE.get("terminal"):
        STATE["terminal"]={"reason":"WINDOW_COMPLETE" if snap["valid"] else "WINDOW_COMPLETE_STALE","at":stamp(now),"nav_krw":snap["nav_krw"] if snap["valid"] else None}
    if STATE.get("terminal"):
        STATE["final_snapshot"]=snapshot(now)
    return snap

def buy(s,sym,b,fee,f,now,limit_factor=1.):
    price=b["asks"][0][0]; bid=b["bids"][0][0]
    if price/bid-1>.0025 or abs(price/f["close"]-1)>.01 or price<f["level"]: return False
    if now-b["_receipt"]>5 or now*1000-f["bar"]-60000>125000: return False
    nav=sleeve_nav(s); pos_cap,risk=risk_limits(); spend=min(s["cash"],nav*pos_cap*limit_factor,nav*risk*limit_factor/(f["stop"]+2*(fee+SLIP)))
    if spend<nav*.03: return False
    fill=walk(b,"buy",spend/((1+SLIP)*(1+fee)))
    if not fill: return False
    q,c=fill; cost=c*(1+SLIP)*(1+fee)
    if c/q>f["close"]*1.015: return False
    p={"qty":q,"cost":cost,"entry":now,"stop":f["stop"],"high":0.,"mark":cost,"mark_at":now}
    m=value(p,b,fee)
    if m is None or cost>s["cash"]+1e-6: return False
    p["mark"]=m; p["high"]=m/cost-1
    s["cash"]-=cost; s["positions"][sym]=p
    return True

def exit_reason(p,now):
    r=p["mark"]/p["cost"]-1; p["high"]=max(p["high"],r)
    if r<=-p["stop"]: return "volatility_stop"
    if p["high"]>=.035:
        # No hard profit cap. Trail gains; wider trail once a large trend develops.
        trail=.025 if p["high"]<.10 else .04
        if r<=p["high"]-trail: return "trailing"
    if now-p["entry"]>=45*60 and r<.005: return "no_follow_through"
    return None

# Research on Bithumb uses a separate virtual sleeve. Only STATE["sleeves"] is
# scored by snapshot(). Existing positions/trades/cash are never reset.
def new_bithumb_policy(s,now,epochs=()):
    seed=float(s["cash"])
    return {"mode":"shadow","start":now,"seed":seed,"peak":seed,"mdd":0.,"pilot_start":len(s["trades"]),
            "epochs":list(epochs),"shadow":{"fx":s["fx"],"cash":seed,"positions":{},"trades":[],
                       "cooldown":{},"last_signal":{},"last_feed":now,"signals":0,"rejects":0}}

def policy_init(s,now):
    if "bithumb_policy_v13" not in STATE:
        STATE["bithumb_policy_v13"]=new_bithumb_policy(s,now)
    return STATE["bithumb_policy_v13"]

def pnl_list(trades): return [t["proceeds"]-t["cost"] for t in trades]
def qualifies(trades):
    pnls=pnl_list(trades)
    return len(pnls)>=3 and sum(pnls)>0 and sum(x>0 for x in pnls[-3:])>=2 and sum(pnls[-3:])>0

def policy_report(p):
    sh=p["shadow"]
    return {"mode":p["mode"],"started_at":stamp(p["start"]),"shadow_closed":len(sh["trades"]),
            "shadow_net":round(sleeve_nav(sh)-p["seed"],2),"shadow_mdd_pct":round(100*p["mdd"],3),
            "pilot_start_trades":p["pilot_start"],"epoch_count":len(p["epochs"])}

def report_transition(p,reason):
    print("AURORA_BITHUMB_POLICY "+json.dumps(dict(policy_report(p),reason=reason),separators=(",",":")),flush=True)

def policy_tick(s,now):
    p=policy_init(s,now)
    sh=p["shadow"]
    if p["mode"]=="shadow":
        nav=sleeve_nav(sh)
        if p["peak"]>0:
            p["peak"]=max(p["peak"],nav); p["mdd"]=max(p["mdd"],1-nav/p["peak"])
        if not sh["positions"] and not s["positions"] and p["mdd"]<=.03 and qualifies(sh["trades"]):
            p["mode"]="pilot"; p["pilot_start"]=len(s["trades"])
            report_transition(p,"shadow_forward_net_positive")
    else:
        # Each 3-close live sample either confirms the pilot or returns to research.
        sample=s["trades"][p["pilot_start"]:]
        pnls=pnl_list(sample)
        if not s["positions"] and ((len(pnls)>=2 and all(x<0 for x in pnls[-2:])) or
                                    (len(pnls)>=3 and not qualifies(sample))):
            archive=(p["epochs"]+[dict(policy_report(p),live_closed=len(sample),live_net=sum(pnls))])[-32:]
            p=new_bithumb_policy(s,now,archive); STATE["bithumb_policy_v13"]=p
            report_transition(p,"live_sample_failed")
        elif not s["positions"] and len(pnls)>=3 and qualifies(sample):
            p["mode"]="active"; p["pilot_start"]=len(s["trades"])
            report_transition(p,"live_sample_confirmed")
    return p

def fee_confirmed(rows,btc,fee):
    f=confirmed(rows,btc)
    # Require excess closed-bar momentum to clear twice the modeled round-trip
    # fee/slippage. This is a prospective candidate, not a return prediction.
    if not f or ret(rows,5)-ret(btc,5)<4*(fee+SLIP): return None
    return f

def update_shadow(ex,p,fee,now):
    sh=p["shadow"]
    with LOCK:
        if STATE.get("terminal"): return
        sh["last_feed"]=now
        symbols=list(sh["positions"])
    for sym in symbols:
        try: b=fresh_book(ex,sym)
        except Exception: continue
        with LOCK:
            if STATE.get("terminal"): return
            pos=sh["positions"].get(sym)
            if pos is None: continue
            m=value(pos,b,fee)
            if m is None: continue
            pos["mark"]=m;pos["mark_at"]=time.time()
            reason=exit_reason(pos,pos["mark_at"])
            if reason:
                sh["cash"]+=m
                sh["trades"].append({"symbol":sym,"entry":pos["entry"],"exit":pos["mark_at"],"cost":pos["cost"],"proceeds":m,"reason":reason})
                del sh["positions"][sym];sh["cooldown"][sym]=time.time()+1800
            nav=sleeve_nav(sh)
            if p["peak"]>0:
                p["peak"]=max(p["peak"],nav); p["mdd"]=max(p["mdd"],1-nav/p["peak"])
            if reason: report_transition(p,"shadow_close")
            save()

def worker(v):
    quote=QUOTES[v]; fee=FEES[v]; ex=exchange(v); markets=None
    history=deque()
    while True:
        loop=time.time()
        with LOCK:
            if STATE.get("terminal"): return
            s=STATE["sleeves"][v]; held=list(s["positions"])
        try:
            if markets is None: markets=ex.load_markets()
            ticks=ex.fetch_tickers()
            now=time.time()
            # Breadth scan: any liquid active spot market (not top-16); momentum rank decides which candles to fetch.
            current={}
            for sym,t in ticks.items():
                m=markets.get(sym)
                if not m or not m.get("spot") or m.get("active") is False or m.get("quote")!=quote or m.get("base") in EXCLUDE or m.get("base")=="BTC": continue
                base=m.get("base","")
                if base.endswith(("3L","3S","5L","5S","UP","DOWN","BULL","BEAR")): continue
                if not good(t.get("last")) or turnover(t)*s["fx"]<500_000_000: continue
                current[sym]=t["last"]
            if not current: raise ValueError("no liquid universe")
            history.append((now,current))
            while len(history)>1 and now-history[0][0]>300: history.popleft()
            with LOCK:
                if STATE.get("terminal"): return
                s["last_feed"]=now; s["cycles"]+=1; s["last_error"]=None; s["candidates"]=len(current)
            for sym in held:
                try: b=fresh_book(ex,sym)
                except Exception: continue
                with LOCK:
                    if STATE.get("terminal"): return
                    p=s["positions"].get(sym)
                    if p is None: continue
                    m=value(p,b,fee)
                    if m is None: continue
                    p["mark"]=m; p["mark_at"]=time.time()
                    reason=exit_reason(p,p["mark_at"])
                    if reason:
                        s["cash"]+=m
                        s["trades"].append({"symbol":sym,"entry":p["entry"],"exit":p["mark_at"],"cost":p["cost"],"proceeds":m,"reason":reason})
                        del s["positions"][sym]; s["cooldown"][sym]=time.time()+1800
                    update_terminal(time.time()); save()
            # Bithumb's fee-adjusted candidate is evaluated independently before
            # actual pilot entry. Other venue workers retain v1.2 entry behavior.
            policy=None;target=s;factor=1.
            if v=="bithumb":
                with LOCK:
                    if STATE.get("terminal"): return
                    policy=policy_init(s,time.time())
                if policy["mode"]=="shadow":
                    # Shadow has its own ledger; fetching a public book cannot touch live cash.
                    update_shadow(ex,policy,fee,time.time())
                with LOCK:
                    if STATE.get("terminal"): return
                    policy=policy_tick(s,time.time())
                    target=policy["shadow"] if policy["mode"]=="shadow" else s
                    factor=.5 if policy["mode"] in ("shadow","pilot") else 1.
                    save()
            with LOCK:
                if STATE.get("terminal"): return
                remaining=1-len(target["positions"])
                can_enter=remaining>0 and not (target is not s and s["positions"]) and time.time()>=pause_until(target) and time.time()<STATE["start"]+WINDOW-120 and fresh(target,time.time())
            if can_enter:
                old=next((prices for ts,prices in history if 120<=now-ts<=300),None)
                if old:
                    movers=sorted([(p/old[sym]-1,sym) for sym,p in current.items() if sym in old and .004<=p/old[sym]-1<=.065],reverse=True)[:10]
                    if movers:
                        btc=closed(ex.fetch_ohlcv("BTC/"+quote,"1m",limit=45),time.time()*1000)
                        if btc:
                            signals=[]
                            for _,sym in movers:
                                with LOCK:
                                    if sym in target["positions"] or target["cooldown"].get(sym,0)>time.time(): continue
                                try:
                                    rows=closed(ex.fetch_ohlcv(sym,"1m",limit=45),time.time()*1000)
                                    f=fee_confirmed(rows,btc,fee) if v=="bithumb" else confirmed(rows,btc)
                                except Exception: continue
                                if f: signals.append((f["score"],sym,f))
                            for _,sym,f in sorted(signals,reverse=True):
                                with LOCK:
                                    if STATE.get("terminal") or len(target["positions"])>=1: break
                                    if target["last_signal"].get(sym)==f["bar"]: continue
                                    target["last_signal"][sym]=f["bar"]; target["signals"]+=1
                                try: b=fresh_book(ex,sym)
                                except Exception: b=None
                                with LOCK:
                                    if STATE.get("terminal") or time.time()>=STATE["start"]+WINDOW-120: break
                                    if not b or time.time()*1000-f["bar"]-60000>60000 or not buy(target,sym,b,fee,f,time.time(),factor): target["rejects"]+=1
                                    update_terminal(time.time()); save()
            with LOCK:
                if STATE.get("terminal"): return
                update_terminal(time.time()); save()
        except Exception as e:
            with LOCK:
                s["errors"]+=1; s["last_error"]=(type(e).__name__+": "+str(e))[:180]; save()
        time.sleep(max(1,POLL-(time.time()-loop)))

def probe(v):
    try:
        ex=exchange(v); ms=ex.load_markets(); ticks=ex.fetch_tickers()
        btc="BTC/"+QUOTES[v]
        rows=closed(ex.fetch_ohlcv(btc,"1m",limit=45),time.time()*1000)
        b=fresh_book(ex,btc)
        res={"venue":v,"ok":len(rows)>=32 and btc in ticks,"bars":len(rows),"bid":b["bids"][0][0],"ask":b["asks"][0][0]}
        if v=="upbit":
            fx=fresh_book(ex,"USDT/KRW"); res["fx"]=(fx["asks"][0][0]+fx["bids"][0][0])/2
            res["ok"]=res["ok"] and good(res["fx"])
        return res
    except Exception as e: return {"venue":v,"ok":False,"error":type(e).__name__+": "+str(e)[:220]}

def preflight():
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as p: return list(p.map(probe,QUOTES))

def initialize(fx,now):
    global STATE
    STATE={"version":"1.0.0","start":now,"fx":fx,"peak":START_KRW,"mdd":0.,"terminal":None,"sleeves":{}}
    for v in QUOTES:
        factor=fx if v=="binance" else 1.
        STATE["sleeves"][v]={"fx":factor,"cash":START_KRW/3/factor,"positions":{},"trades":[],"cooldown":{},"last_signal":{},"last_feed":now,
                             "cycles":0,"errors":0,"last_error":None,"candidates":0,"signals":0,"rejects":0}
    save()

def main():
    global STATE
    rail=any(os.getenv(k) for k in ("RAILWAY_PROJECT_ID","RAILWAY_ENVIRONMENT_ID","RAILWAY_ENVIRONMENT"))
    if rail and not(os.getenv("RAILWAY_VOLUME_MOUNT_PATH")==str(DATA) or os.path.ismount(DATA)):
        print("AURORA_WAIT_VOLUME no experiment started",flush=True)
        while True: time.sleep(60)
    DATA.mkdir(parents=True,exist_ok=True)
    if FILE.exists():
        STATE=json.loads(FILE.read_text())
        if STATE.get("version")!="1.0.0": raise RuntimeError("state version mismatch: no reset")
    else:
        if rail: raise RuntimeError("Missing original contest state: refusing to restart competition")
        while True:
            r=preflight()
            print("AURORA_PREFLIGHT "+json.dumps(r,separators=(",",":")),flush=True)
            if all(x["ok"] for x in r): break
            time.sleep(120)
        initialize(next(x["fx"] for x in r if x["venue"]=="upbit"),time.time())
    if STATE.get("terminal"):
        print("AURORA_FINAL "+json.dumps(STATE["final_snapshot"],separators=(",",":")),flush=True); return
    def observe():
        try:
            import observer
            observer.run(lambda: bool(STATE.get("terminal")) or time.time()>=STATE["start"]+WINDOW, path=DATA/"aurora_futures_shadow_v1.json")
        except Exception as e:
            print("AURORA_RESEARCH_ERROR "+type(e).__name__+": "+str(e)[:180],flush=True)
    threading.Thread(target=observe,daemon=True).start()
    if "bithumb" in STATE["sleeves"]:
        policy_init(STATE["sleeves"]["bithumb"],time.time()); save()
        report_transition(STATE["bithumb_policy_v13"],"startup")
    for v in QUOTES: threading.Thread(target=worker,args=(v,),daemon=True).start()
    last_audit=0
    while True:
        with LOCK:
            update_terminal(time.time()); save()
            snap=STATE["final_snapshot"] if STATE.get("terminal") else snapshot(time.time())
            print(("AURORA_FINAL " if STATE.get("terminal") else "AURORA_STATUS ")+json.dumps(snap,separators=(",",":")),flush=True)
            if time.time()-last_audit>=60:
                try:
                    print("AURORA_LEDGER_AUDIT "+json.dumps(audit(time.time(),snap),separators=(",",":"),allow_nan=False),flush=True)
                except Exception as e:
                    print("AURORA_LEDGER_AUDIT_ERROR "+type(e).__name__+": "+str(e)[:180],flush=True)
                last_audit=time.time()
            if STATE.get("terminal"): return
        time.sleep(30)

if __name__=="__main__": main()
