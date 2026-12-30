"""Public-only BTC/USDT candidate terms and executable depth evidence.
Spot REST snapshots without an exchange timestamp cannot certify the 5s rule.
No order placement, simulated capital injection, or product admission.
"""
import argparse,json,base64
from pathlib import Path
from datetime import datetime,timedelta,timezone
from hashlib import sha256
from urllib.request import Request,build_opener
from urllib.error import HTTPError,URLError
from preflight import D,Blocked,Depth,Quote,require,dec
from readiness_v2 import canonical
from dot_public_capture import NoRedirect
from host_product_policy_1539 import Product,base_fee,approved_cost
URLS={
 "gate":dict(terms="https://api.gateio.ws/api/v4/spot/currency_pairs/BTC_USDT",book="https://api.gateio.ws/api/v4/spot/order_book?currency_pair=BTC_USDT&limit=20&with_id=true",chain="https://api.gateio.ws/api/v4/wallet/currency_chains?currency=USDT"),
 "okx":dict(terms="https://www.okx.com/api/v5/public/instruments?instType=SPOT&instId=BTC-USDT",book="https://www.okx.com/api/v5/market/books?instId=BTC-USDT&sz=20"),
 "binance":dict(terms="https://api.binance.com/api/v3/exchangeInfo?symbol=BTCUSDT",book="https://api.binance.com/api/v3/depth?symbol=BTCUSDT&limit=20")}
def now():return datetime.now(timezone.utc)
def capture(venue,kind):
    url=URLS[venue][kind];start=now();status=0;raw=b"";error=""
    try:
        with build_opener(NoRedirect).open(Request(url,headers={"Accept":"application/json"}),timeout=6) as r:
            status=r.status;raw=r.read(512*1024+1)
    except HTTPError as e:
        status=e.code;raw=e.read(512*1024+1);error=f"HTTP {status}"
    except (URLError,TimeoutError,OSError) as e:error=type(e).__name__
    require(len(raw)<=512*1024,"response too large")
    return dict(venue=venue,kind=kind,url=url,requested=start.isoformat(),received=now().isoformat(),status=status,
        error=error,raw_b64=base64.b64encode(raw).decode(),raw_sha256=sha256(raw).hexdigest())
def parse(r):
    require(r["url"]==URLS[r["venue"]][r["kind"]],"wrong evidence source")
    require(datetime.fromisoformat(r["requested"])<=datetime.fromisoformat(r["received"]),"clock reversal")
    raw=base64.b64decode(r["raw_b64"],validate=True);require(sha256(raw).hexdigest()==r["raw_sha256"],"raw hash mismatch")
    require(r["status"]==200 and not r["error"],"public access failed")
    return json.loads(raw)
def terms(r):
    data=parse(r);v=r["venue"]
    if v=="gate":
        require(data["id"]=="BTC_USDT" and data["trade_status"]=="tradable" and data["base"]=="BTC" and data["quote"]=="USDT" and data.get("type")=="normal","wrong Gate spot terms")
        return dict(lot=D(10)**-int(data["amount_precision"]),tick=D(10)**-int(data["precision"]),
                    min_qty=dec(data["min_base_amount"]) if data["min_base_amount"] is not None else None,
                    min_quote=dec(data["min_quote_amount"]) if data["min_quote_amount"] is not None else None,
                    deprecated_api_fee_field=data.get("fee"),available=True)
    if v=="okx":
        require(data["code"]=="0" and len(data["data"])==1,"OKX terms unavailable");t=data["data"][0]
        require(t["instId"]=="BTC-USDT" and t["instType"]=="SPOT" and t["state"]=="live" and t["baseCcy"]=="BTC" and t["quoteCcy"]=="USDT","wrong OKX spot terms")
        return dict(lot=dec(t["lotSz"],positive=True),tick=dec(t["tickSz"],positive=True),min_qty=dec(t["minSz"],positive=True),min_quote=None,available=True,
                    fee_group=t.get("groupId"))
    require(len(data["symbols"])==1,"Binance spot symbol absent");t=data["symbols"][0]
    require(t["symbol"]=="BTCUSDT" and t["status"]=="TRADING" and t["baseAsset"]=="BTC" and t["quoteAsset"]=="USDT" and t["isSpotTradingAllowed"] is True,"wrong Binance spot terms")
    f={x["filterType"]:x for x in t["filters"]}
    return dict(lot=dec(f["LOT_SIZE"]["stepSize"],positive=True),market_lot=f.get("MARKET_LOT_SIZE"),tick=dec(f["PRICE_FILTER"]["tickSize"],positive=True),
                min_qty=dec(f["LOT_SIZE"]["minQty"],positive=True),notional_filters={k:x for k,x in f.items() if k in ("NOTIONAL","MIN_NOTIONAL")},available=True)
def quote(r,signal):
    d=parse(r);v=r["venue"];got=datetime.fromisoformat(r["received"]);requested=datetime.fromisoformat(r["requested"])
    require(signal<requested<=got,"book requested before signal")
    if v=="gate":
        stamp=int(d["update"]);bid=d["bids"];ask=d["asks"];uid=str(d["id"])
    elif v=="okx":
        require(d["code"]=="0" and len(d["data"])==1,"OKX book unavailable")
        row=d["data"][0];stamp=int(row["ts"]);bid=row["bids"];ask=row["asks"];uid=str(row.get("seqId",stamp))
    else:
        # REST depth lastUpdateId is not exchange publication time.
        require(False,"Binance spot REST depth lacks exchange timestamp; use verified real-time feed")
    q=Quote(v,"BTC/USDT","spot",v+":"+uid,datetime.fromtimestamp(stamp/1000,timezone.utc),got,
            tuple((dec(x[0],positive=True),dec(x[1],positive=True)) for x in bid),
            tuple((dec(x[0],positive=True),dec(x[1],positive=True)) for x in ask))
    q.validate(got,signal);return q
def evaluate(records,signal,fee_checked_at=None):
    by={r["kind"]:r for r in records};venue=records[0]["venue"];p=Product(venue,"BTC/USDT","spot","USDT")
    out=dict(venue=venue,product=p.json(),baseline_rate=base_fee(p),score_eligible=False,venue_admitted=False,
        status={k:r["status"] for k,r in by.items()},signal=signal,official_fee=None)
    try:out["terms"]=terms(by["terms"])
    except (Blocked,KeyError,ValueError) as e:out["terms_blocker"]=str(e)
    if "book" in by:
        try:
            q=quote(by["book"],signal);lot=out["terms"]["lot"];qty=D(".0002")
            require(qty%lot==0 and (out["terms"].get("min_qty") is None or qty>=out["terms"]["min_qty"]),"candidate qty below lot")
            plan=Depth().plan(q,"buy",qty,q.receipt,signal);gross=plan[2]
            require(out["terms"].get("min_quote") is None or gross>=out["terms"]["min_quote"],"candidate qty below quote minimum")
            out["quote_depth_example"]=dict(quantity=qty,gross=gross,top_bid=q.bids[0][0],top_ask=q.asks[0][0],venue_at=q.venue_at,received=q.receipt,
                   quote_id=q.update_id,not_a_fill=True)
            if venue=="gate" and fee_checked_at:
                f=dict(product=p.json(),rate=".001",official=True,basis="undiscounted_regular_market_taker",
                    url="https://www.gate.com/announcements/article/50390",checked_at=fee_checked_at)
                out["official_fee"]=approved_cost(p,f,gross,q.receipt)
        except (Blocked,KeyError,ValueError) as e:out["book_blocker"]=str(e)
    if "chain" in by:
        try:
            row=next(x for x in parse(by["chain"]) if x["chain"]=="TRX")
            out["TRC20_status"]=row
            out["withdrawal_fee"]=None;out["minimum_deposit"]=None
        except (Blocked,KeyError,StopIteration) as e:out["chain_blocker"]=str(e)
    out["remaining"]=["actual inventory and fee asset accounting","verified capital route","complete product replay and disclosure"]
    if venue!="gate":out["remaining"].append("exact official pair fee/higher-tier check")
    return out
def run(root,fee_checked_at):
    root=Path(root);root.mkdir(exist_ok=False);results=[]
    for v in URLS:
        t=capture(v,"terms");records=[t];sig=now()
        if t["status"]==200:records.append(capture(v,"book"))
        if v=="gate" and t["status"]==200:records.append(capture(v,"chain"))
        for r in records:(root/(v+"_"+r["kind"]+".json")).write_text(canonical(r)+"\n")
        results.append(evaluate(records,sig,fee_checked_at))
    (root/"result.json").write_text(canonical(results)+"\n");return results
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--gate-official-fee-checked-at");a=p.parse_args()
    print(canonical(run(a.root,a.gate_official_fee_checked_at)))
