"""Public live data contract test; does not create orders or alter tournament state."""
import concurrent.futures, json, time
import ccxt
from arena import VENUES, closed, fresh_book, turnover

def probe(venue):
    quote,_,_=VENUES[venue]
    ex=getattr(ccxt,venue)({"enableRateLimit":True,"timeout":15000,"options":{"defaultType":"spot"}})
    try:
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

if __name__=="__main__":
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(probe,VENUES))
    print("PUBLIC_CONNECTIVITY "+json.dumps(results),flush=True)
    if not all(r["ok"] for r in results): raise SystemExit(1)
