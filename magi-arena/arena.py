"""MAGI Arena: forward-only public-market paper simulation. No private API or orders."""
import json, math, os, statistics, threading, time, sys, concurrent.futures
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from src.flow_wave.engine import FlowWaveDetector, WaveObservation

DAY = 86400
WINDOW = 7 * DAY
POLL = 60
VENUES = {"upbit": ("KRW", 250_000, .001), "bithumb": ("KRW", 250_000, .001),
          "binance": ("USDT", 185, .001), "bitget": ("USDT", 185, .001)}
# Fees are conservative modeling assumptions, not account-specific fee schedules.
SLIP = .001
MODELS = {
    "ignition": {"stop": .025, "take": .06, "hold": 40*60, "daily_stop": .05},
    "reversal": {"stop": .015, "take": .025, "hold": 30*60, "daily_stop": .03},
    "relative_strength": {"stop": .02, "take": .04, "hold": 60*60, "daily_stop": .04},
    "flow_wave_1m": {"stop": .02, "take": .04, "hold": 40*60, "daily_stop": .04},
}
EXCLUDE = {"USDT","USDC","DAI","FDUSD","TUSD","USDP","BUSD","USD1","USDE","EURC","USTC"}
DATA = Path(os.getenv("ARENA_DATA", "/data"))
LOCK = threading.RLock()
STATES = {}
START = 0.0
FLOW_OBS = {}
COMMON_BASES={"ETH","XRP","SOL","DOGE","ADA","AVAX","LINK","TRX","LTC","BCH","DOT","NEAR","ATOM","SUI","APT","ARB","OP","TON","ETC","XLM","FIL","HBAR","UNI","AAVE","ALGO"}

def make_exchange(venue):
    import ccxt
    ex=getattr(ccxt,venue)({"enableRateLimit":True,"timeout":12000,"options":{"defaultType":"spot"}})
    if venue=="binance":
        # Official public-market-only endpoint; no private account or trading API.
        ex.urls["api"]["public"]="https://data-api.binance.vision/api/v3"
        ex.options["fetchMarkets"]={"types":["spot"]}
        ex.has["fetchCurrencies"]=False
    return ex

def atomic(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, allow_nan=False, separators=(",",":")))
    os.replace(tmp, path)

def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()

def valid_number(x):
    return isinstance(x,(int,float)) and math.isfinite(x) and x>0

def turnover(t):
    v = t.get("quoteVolume")
    if valid_number(v): return v
    b,p = t.get("baseVolume"),t.get("last")
    return b*p if valid_number(b) and valid_number(p) else 0

def closed(rows, now_ms):
    out = [r for r in rows if len(r)>=6 and r[0]+60000<=now_ms]
    out.sort(key=lambda r:r[0])
    out = out[-36:]
    if len(out)<32 or now_ms-(out[-1][0]+60000)>125000: return []
    if any(b[0]-a[0]!=60000 for a,b in zip(out,out[1:])): return []
    if any(not all(valid_number(x) for x in r[1:5]) or not isinstance(r[5],(int,float)) or not math.isfinite(r[5]) or r[5]<0 for r in out): return []
    return out

def ret(rows,n,idx=-1):
    return rows[idx][4]/rows[idx-n][4]-1

def volume_ratio(rows,idx=-1):
    i = idx if idx>=0 else len(rows)+idx
    base=statistics.median([r[5] for r in rows[i-25:i-3]])
    return statistics.mean([r[5] for r in rows[i-2:i+1]])/base if base>0 else 0

def signal(model, r, btc, median5):
    if not r or not btc: return False
    p=r[-1][4]; vol=volume_ratio(r); r3=ret(r,3); r15=ret(r,15)
    if ret(btc,15)<-.02: return False
    if model=="ignition":
        level=max(x[2] for x in r[-16:-1])
        return .01<=r3<=.04 and vol>=2.5 and level<p<=level*1.01 and ret(btc,15)>-.008 and r3>ret(btc,3)
    if model=="reversal":
        shock=any(ret(r,5,i)-median5<=-.02 and volume_ratio(r,i)>=3 for i in (-3,-2))
        low=min(x[3] for x in r[-3:])
        return shock and p>r[-2][2] and p>=low*1.005
    if model=="relative_strength":
        return .003<=r3<=.03 and .015<=r15<=.08 and ret(r,5)-median5>=.007 and vol>=1.5 and p>max(x[2] for x in r[-7:-1])
    return False

def flow_candidates(venue,candles,btc,now):
    """Candle-interval cross-venue proxy using the existing MAGI FlowWaveDetector.
    It does not infer subsecond order-flow, trade side, or liquidity stress.
    Only equal completed candles of whitelisted common assets are compared.
    """
    chosen=set()
    with LOCK:
        for sym,r in candles.items():
            base=sym.split("/")[0]
            if base not in COMMON_BASES: continue
            FLOW_OBS.setdefault(base,{})[venue]=(r[-1][0],now,ret(r,3)*10000,volume_ratio(r))
        if ret(candles[btc],15)<-.008: return chosen
        for sym,r in candles.items():
            base=sym.split("/")[0]
            if base not in COMMON_BASES: continue
            local=FLOW_OBS[base][venue]
            if not 30<=local[2]<=250 or local[3]<1.2: continue
            observed=[(v,o) for v,o in FLOW_OBS[base].items() if o[0]==local[0] and now-o[1]<=90 and o[2]>=30 and o[3]>=1.2]
            if len(observed)<2 or not any(v!=venue and o[2]>=local[2]+45 and o[3]>=2 for v,o in observed): continue
            detector=FlowWaveDetector(window_ms=90000,min_volume_burst=1.2,min_micro_score=100,min_venues=2,target_exchange=venue)
            result=None
            for v,o in sorted(observed,key=lambda x:x[1][1]):
                result=detector.on_observation(WaveObservation(exchange=v,symbol=base,ts_ms=int(o[1]*1000),direction="UP",volume_burst=o[3],micro_score=0,price_move_bps=o[2]))
            if result and (result.remaining_response_gap_bps or 0)>=45: chosen.add(sym)
    return chosen

def book_price(book,side,amount):
    """Walk actual displayed depth; amount is quote budget for buy, base qty for sell."""
    levels=book.get("asks" if side=="buy" else "bids") or []
    remaining=amount; qty=cost=0.0
    for level in levels:
        if len(level)<2 or not valid_number(level[0]) or not valid_number(level[1]): continue
        price,depth=level[:2]
        q=min(depth,remaining/price if side=="buy" else remaining)
        qty+=q; cost+=q*price
        remaining-=q*price if side=="buy" else q
        if remaining<=max(amount*1e-9,1e-10): break
    return (qty,cost) if qty>0 and remaining<=max(amount*1e-9,1e-10) else None

def new_model(seed):
    return {"cash":seed,"positions":{},"trades":[],"nav":seed,"peak":seed,"mdd":0.0,
            "daily":[],"day":0,"opening":seed,"cooldowns":{},"signals":0,"rejects":0,"stale":0,
            "last_mark":0,"last_signal":{}}

def fresh_book(ex,symbol):
    before=time.time()
    b=ex.fetch_order_book(symbol)
    now=time.time()
    if now-before>10: raise ValueError("slow book")
    ts=b.get("timestamp")
    if ts and (now*1000-ts>15000 or ts>now*1000+5000): raise ValueError("stale book")
    bids,asks=b.get("bids") or [],b.get("asks") or []
    if not bids or not asks or not valid_number(bids[0][0]) or not valid_number(asks[0][0]) or bids[0][0]>=asks[0][0]:
        raise ValueError("invalid book")
    b["_received_at"]=now
    return b

def buy(m,sym,b,fee,now,amount):
    avail=min(m["cash"],amount)
    budget=avail/(1+fee)/(1+SLIP)
    fill=book_price(b,"buy",budget)
    if not fill: return False
    q,c=fill
    paid=c*(1+SLIP)*(1+fee)
    if paid>m["cash"]+1e-7: return False
    m["cash"]-=paid
    m["positions"][sym]={"qty":q,"cost":paid,"entered":now,"high":0,"mark":paid}
    return True

def sell(m,sym,b,fee,now,reason):
    p=m["positions"][sym]
    f=book_price(b,"sell",p["qty"])
    if not f: return False
    proceeds=f[1]*(1-SLIP)*(1-fee)
    m["cash"]+=proceeds
    m["trades"].append({"symbol":sym,"entry":p["entered"],"exit":now,"cost":p["cost"],
                        "proceeds":proceeds,"pnl":proceeds/p["cost"]-1,"reason":reason})
    del m["positions"][sym]
    m["cooldowns"][sym]=now+1800
    return True

def mark(m,books,fee,now):
    complete=True
    for sym,p in m["positions"].items():
        f=book_price(books[sym],"sell",p["qty"]) if sym in books else None
        if f:
            p["mark"]=f[1]*(1-SLIP)*(1-fee)
        else: complete=False
    m["nav"]=m["cash"]+sum(p["mark"] for p in m["positions"].values())
    if complete:
        m["last_mark"]=now
        m["peak"]=max(m["peak"],m["nav"])
        m["mdd"]=max(m["mdd"],1-m["nav"]/m["peak"])
    else: m["stale"]+=1
    return complete

def roll_day(m,day,now):
    while m["day"]<day:
        boundary=START+(m["day"]+1)*DAY
        good=0<=boundary-m["last_mark"]<=2*POLL and m["opening"]>0
        m["daily"].append({"day":m["day"]+1,"return":m["nav"]/m["opening"]-1 if good and m["opening"]>0 else None,
                           "start_nav":m["opening"] if good else None,"end_nav":m["nav"] if good else None,"valid":good})
        m["opening"]=m["nav"] if good else 0
        m["day"]+=1
    if not m["opening"] and 0<=now-(START+day*DAY)<=2*POLL:
        m["opening"]=m["nav"]

def model_run(m,name,candles,books,fee,seed,now,day,cutoff,median5,btc,flow_ok):
    params=MODELS.get(name)
    roll_day(m,day,now)
    complete=mark(m,books,fee,now)
    for sym,p in list(m["positions"].items()):
        if sym not in books: continue
        change=p["mark"]/p["cost"]-1
        p["high"]=max(p["high"],change)
        reason=None
        if cutoff-now<=180: reason="competition_end"
        elif name!="btc_hold":
            if change<=-params["stop"]: reason="stop"
            elif change>=params["take"]: reason="take"
            elif name=="ignition" and p["high"]>=.03 and change<=p["high"]-.015: reason="trail"
            elif now-p["entered"]>=params["hold"]: reason="timeout"
        if reason and not sell(m,sym,books[sym],fee,now,reason): m["rejects"]+=1
    mark(m,books,fee,now)
    if not complete or cutoff-now<=240 or day>=7: return
    if name=="btc_hold":
        if not m["trades"] and not m["positions"] and btc in books:
            buy(m,btc,books[btc],fee,now,m["cash"])
        return
    if not m["opening"] or m["nav"]/m["opening"]-1<=-params["daily_stop"]: return
    for sym,r in candles.items():
        if sym==btc or sym in m["positions"] or len(m["positions"])>=4 or m["cooldowns"].get(sym,0)>now: continue
        if not (sym in flow_ok if name=="flow_wave_1m" else signal(name,r,candles.get(btc,[]),median5)): continue
        if m["last_signal"].get(sym)==r[-1][0]: continue
        m["last_signal"][sym]=r[-1][0]; m["signals"]+=1
        b=books.get(sym)
        if not b: m["rejects"]+=1; continue
        bid,ask=b["bids"][0][0],b["asks"][0][0]
        spread=ask/bid-1
        if spread>.002 or abs(ask/r[-1][4]-1)>.008 or (name=="ignition" and ask<=max(x[2] for x in r[-16:-1])):
            m["rejects"]+=1; continue
        size=min(m["nav"]*.20,m["nav"]*.005/(params["stop"]+2*(fee+SLIP)))
        if size<seed*.01 or not buy(m,sym,b,fee,now,size): m["rejects"]+=1
    mark(m,books,fee,now)

def worker(venue):
    quote,seed,fee=VENUES[venue]
    path=DATA/(venue+".json")
    state=json.loads(path.read_text()) if path.exists() else {
        "venue":venue,"quote":quote,"seed":seed,"fee_assumption":fee,"slippage_assumption":SLIP,
        "models":{x:new_model(seed) for x in [*MODELS,"btc_hold"]},
        "successful_cycles":0,"failed_cycles":0,"last_success":0,"last_error":None,"seen_symbols":0,"book_rejects":0,"finished":False}
    ex=make_exchange(venue)
    markets=None; end=START+WINDOW; btc="BTC/"+quote
    with LOCK: STATES[venue]=state
    while True:
        loop=time.time()
        if loop>=end:
            with LOCK:
                for m in state["models"].values(): roll_day(m,7,end)
                state["finished"]=True; atomic(path,state)
            return
        try:
            if markets is None: markets=ex.load_markets()
            tickers=ex.fetch_tickers()
            universe=sorted([s for s,t in tickers.items() if s in markets and markets[s].get("spot") and markets[s].get("active") is not False
                             and markets[s].get("quote")==quote and markets[s].get("base") not in EXCLUDE and s!=btc and turnover(t)>0],
                            key=lambda s:turnover(tickers[s]),reverse=True)[:16]
            if len(universe)<6 or btc not in markets: raise ValueError("insufficient eligible spot universe")
            held={s for m in state["models"].values() for s in m["positions"]}
            syms=list(dict.fromkeys([btc,*sorted(held),*universe]))
            candles={}
            for sym in syms:
                try:
                    r=closed(ex.fetch_ohlcv(sym,"1m",limit=40),time.time()*1000)
                    if r: candles[sym]=r
                except Exception: pass
            if btc not in candles or len(candles)<7: raise ValueError("insufficient fresh continuous candles")
            med=statistics.median(ret(candles[s],5) for s in universe if s in candles)
            flow_ok=flow_candidates(venue,candles,btc,time.time())
            needs={btc,*held,*flow_ok}
            for sym,r in candles.items():
                if any(signal(name,r,candles[btc],med) for name in MODELS): needs.add(sym)
            books={}
            for sym in sorted(needs):
                try: books[sym]=fresh_book(ex,sym)
                except Exception: pass
            # Reject books acquired too long before decision via a bounded cycle; use per-book receipt time.
            now=time.time()
            books={sym:b for sym,b in books.items() if now-b["_received_at"]<=10}
            candles={sym:r for sym,r in candles.items() if now*1000-r[-1][0]-60000<=125000}
            if btc not in candles: raise ValueError("benchmark candle expired during cycle")
            if now>=end: continue
            if not books: raise ValueError("no executable books")
            with LOCK:
                state["seen_symbols"]=len(candles); state["book_rejects"]+=len(needs)-len(books)
                for name,m in state["models"].items():
                    model_run(m,name,candles,books,fee,seed,now,int((now-START)//DAY),end,med,btc,flow_ok)
                state["successful_cycles"]+=1; state["last_success"]=now; state["last_error"]=None
                atomic(path,state)
        except Exception as e:
            with LOCK:
                state["failed_cycles"]+=1; state["last_error"]=(type(e).__name__+": "+str(e))[:220]
                atomic(path,state)
        time.sleep(max(1,POLL-(time.time()-loop)))

def summary():
    now=time.time()
    with LOCK:
        venues={}
        for v,s in STATES.items():
            venues[v]={k:s[k] for k in ["quote","seed","fee_assumption","slippage_assumption","successful_cycles","failed_cycles","last_success","last_error","seen_symbols","book_rejects","finished"]}
            venues[v]["models"]={}
            for name,m in s["models"].items():
                venues[v]["models"][name]={"net_return":m["nav"]/s["seed"]-1,"mdd":m["mdd"],"trades":len(m["trades"]),
                    "open":len(m["positions"]),"wins":sum(t["pnl"]>0 for t in m["trades"]),"daily":m["daily"],
                    "signals":m["signals"],"rejects":m["rejects"],"stale_marks":m["stale"],"last_mark":m["last_mark"]}
        scores=[]
        expected=max(1,min(WINDOW,now-START)/POLL)
        for n in [*MODELS,"btc_hold"]:
            ss=[s["models"][n] for s in venues.values()]
            complete=len(ss)==4 and all(s["successful_cycles"]/expected>=.75 and s["models"][n]["last_mark"]>=min(now,START+WINDOW)-180 for s in venues.values())
            if now>=START+WINDOW: complete=complete and all(not m["open"] and len(m["daily"])==7 and all(d["valid"] for d in m["daily"]) for m in ss)
            daily=[]
            for d in range(7):
                if len(ss)==4 and all(len(m["daily"])>d and m["daily"][d]["valid"] for m in ss):
                    pairs=[(v["models"][n]["daily"][d],v["seed"]) for v in venues.values()]
                    daily.append(sum(x["end_nav"]/seed for x,seed in pairs)/sum(x["start_nav"]/seed for x,seed in pairs)-1)
                else: daily.append(None)
            scores.append({"model":n,"net_return":sum(m["net_return"] for m in ss)/4 if len(ss)==4 else None,
                           "max_venue_drawdown":max((m["mdd"] for m in ss),default=None),"trades":sum(m["trades"] for m in ss),
                           "daily_normalized_portfolio_return":daily,"target_days":sum(d is not None and d>=.15 for d in daily),"coverage_qualified":complete})
        qualified=[s for s in scores if s["model"] in MODELS and s["coverage_qualified"] and s["trades"]>=30 and s["net_return"] is not None]
        best=max(qualified,key=lambda s:s["net_return"],default=None)
        return {"winner_candidate":best["model"] if now>=START+WINDOW and best else None,
                "objective_met":bool(now>=START+WINDOW and best and best["target_days"]==7),
                "mode":"PAPER_ONLY","start_utc":stamp(START),"end_utc":stamp(START+WINDOW),"asof_utc":stamp(now),
                "elapsed_days":max(0,min(7,(now-START)/DAY)),"finished":now>=START+WINDOW,"venues":venues,
                "scores":scores,"cash_baseline_return":0,"note":"No real orders; unqualified data cannot win; fees and slippage are assumptions."}

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/","/health","/status"):
            self.send_error(404); return
        payload=json.dumps({"ok":True,"mode":"PAPER_ONLY"} if self.path=="/health" else summary()).encode()
        self.send_response(200); self.send_header("Content-Type","application/json"); self.end_headers(); self.wfile.write(payload)

def probe(venue):
    quote,_,_=VENUES[venue]
    try:
        ex=make_exchange(venue)
        m=ex.load_markets()
        b="BTC/"+quote
        ticks=ex.fetch_tickers()
        liquid=[s for s,t in ticks.items() if s in m and m[s].get("spot") and m[s].get("quote")==quote and turnover(t)>0]
        r=closed(ex.fetch_ohlcv(b,"1m",limit=40),time.time()*1000)
        book=fresh_book(ex,b)
        return {"venue":venue,"ok":len(r)>=32 and len(liquid)>=7,"market_count":len(liquid),
                "complete_bars":len(r),"bid":book["bids"][0][0],"ask":book["asks"][0][0]}
    except Exception as e:
        return {"venue":venue,"ok":False,"error":type(e).__name__+": "+str(e)[:250]}

def preflight():
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(probe,VENUES))

def main():
    global START
    on_railway=any(os.getenv(k) for k in ["RAILWAY_PROJECT_ID","RAILWAY_ENVIRONMENT_ID","RAILWAY_ENVIRONMENT"])
    attached=os.getenv("RAILWAY_VOLUME_MOUNT_PATH")==str(DATA) or os.path.ismount(DATA)
    if on_railway and not attached:
        print("PAPER_ONLY: waiting for persistent /data mount; no experiment started",flush=True)
        while True: time.sleep(60)
    DATA.mkdir(parents=True,exist_ok=True)
    p=DATA/"experiment.json"
    if p.exists(): START=json.loads(p.read_text())["start"]
    else:
        while True:
            checks=preflight()
            print("ARENA_PREFLIGHT "+json.dumps(checks),flush=True)
            if all(v["ok"] for v in checks): break
            time.sleep(300)
        START=time.time(); atomic(p,{"start":START,"version":1,"window":WINDOW})
    for v in VENUES: threading.Thread(target=worker,args=(v,),daemon=True).start()
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0",int(os.getenv("PORT","8080"))),Handler).serve_forever,daemon=True).start()
    while True:
        report=summary()
        print("ARENA_STATUS "+json.dumps({k:v for k,v in report.items() if k!="venues"},separators=(",",":")),flush=True)
        for v,s in report["venues"].items():
            print("ARENA_VENUE "+v+" "+json.dumps(s,separators=(",",":")),flush=True)
        time.sleep(300)

if __name__=="__main__": main()
