"""Public quotes only. No positions, account access or execution."""
import json, math, time, subprocess

URLS = {
    "OKX": "https://www.okx.com/api/v5/market/tickers?instType=SWAP",
    "Gate": "https://api.gateio.ws/api/v4/futures/usdt/tickers",
}

def read(url):
    return json.loads(subprocess.check_output(["curl","-fsS","--max-time","5",url], timeout=7))

def quotes(venue, data, now):
    ok = venue == "OKX"
    fields = (("instId","bidPx","askPx","ts","bidSz","askSz") if ok else
              ("contract","highest_bid","lowest_ask","cur_time","highest_size","lowest_size"))
    suffix = "-USDT-SWAP" if ok else "_USDT"
    result = {}
    for row in data["data"] if ok else data:
        try:
            name = row[fields[0]]
            if not name.endswith(suffix): continue
            bid,ask,ts,bs,az = [float(row[k]) for k in fields[1:]]
            if not all(math.isfinite(x) and x>0 for x in (bid,ask,ts,bs,az)): continue
            if bid>ask or not -3 <= now-ts/1000 <= 45: continue
            q = dict(contract=name,bid=bid,ask=ask,ts=ts/1000,bid_size=bs,ask_size=az)
            if not ok: q["funding_snapshot"] = row.get("funding_rate")
            result[name[:-len(suffix)]] = q
        except (ValueError, KeyError, TypeError):
            continue
    return result

def update(hist, venue, book, signals, now):
    for row in hist:
        if row["venue"] != venue or "status" in row: continue
        age = now-row["at"]
        q = book.get(row["asset"])
        if age > 4550:
            row["status"] = "missing"
        elif q and 3600 <= q["ts"]-row["start"]["ts"] <= 4500:
            # One unit sold at bid and covered at ask. Not a portfolio return.
            ratio = q["ask"]/row["start"]["bid"]
            row.update(status="observed", end=q, short_move=1-ratio,
                       stress_before_funding=1-ratio-0.001*(1+ratio))
    seen = {(r["venue"],r["asset"],r["bar"]) for r in hist}
    for s in signals:
        asset = s["market"].removeprefix("KRW-")
        q = book.get(asset)
        if not s["momentum"] or not q or (venue,asset,s["bar"]) in seen: continue
        if q["ask"]/q["bid"] > 1.0035 or q["ts"] < s.get("at",0): continue
        hist.append(dict(venue=venue, asset=asset, bar=s["bar"], at=now, start=q))
        seen.add((venue,asset,s["bar"]))

def collect(st):
    hist = st.setdefault("overseas_shadow", [])
    active = [s for s in st["shadow_1h"] if 0 <= time.time()-s["at"] < 90 and s["momentum"]]
    health = {}
    for venue,url in URLS.items():
        try:
            data = read(url)
            now = time.time()
            book = quotes(venue,data,now)
            health[venue] = dict(fresh=len(book), at=now)
        except Exception as e:
            health[venue] = dict(error=type(e).__name__, at=time.time())
            book = {}
        update(hist,venue,book,active,time.time())
    st["overseas_health"] = health
    st["overseas_shadow"] = hist[-1200:]
