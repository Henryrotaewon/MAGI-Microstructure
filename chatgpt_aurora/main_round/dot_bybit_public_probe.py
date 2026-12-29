"""Public Bybit BTCUSDT linear feasibility probe. No credentials or orders.
Never retries a regional/access denial or substitutes domains. No venue admission.
"""
import argparse,base64,json
from datetime import datetime,timezone
from decimal import Decimal as D
from hashlib import sha256
from pathlib import Path
from urllib.request import Request,build_opener
from urllib.error import HTTPError,URLError
from urllib.parse import urlencode
from preflight import require,dec
from dot_public_capture import NoRedirect
from readiness_v2 import canonical

BASE="https://api.bybit.com"
SYMBOL="BTCUSDT"
ROUTES={
 "instrument":("/v5/market/instruments-info",{}, "https://bybit-exchange.github.io/docs/v5/market/instrument"),
 "risk":("/v5/market/risk-limit",{}, "https://bybit-exchange.github.io/docs/v5/market/risk-limit"),
 "book":("/v5/market/orderbook",{"limit":50}, "https://bybit-exchange.github.io/docs/v5/market/orderbook"),
 "ticker":("/v5/market/tickers",{}, "https://bybit-exchange.github.io/docs/v5/market/tickers"),
 "funding":("/v5/market/funding/history",{"limit":1}, "https://bybit-exchange.github.io/docs/v5/market/history-fund-rate"),
}
LIMIT=512*1024

def url(kind):
    path,params,_=ROUTES[kind];return BASE+path+"?"+urlencode(dict(category="linear",symbol=SYMBOL,**params))

def capture(kind):
    u=url(kind);sent=datetime.now(timezone.utc);status=0;raw=b"";error=""
    try:
        with build_opener(NoRedirect).open(Request(u,headers={"Accept":"application/json"}),timeout=8) as r:
            status=r.status;raw=r.read(LIMIT+1)
    except HTTPError as e:
        status=e.code;raw=e.read(LIMIT+1);error=f"HTTP {status}"
    except (URLError,TimeoutError) as e:error=type(e).__name__
    received=datetime.now(timezone.utc)
    require(len(raw)<=LIMIT,"response over bound")
    return dict(kind=kind,url=u,docs=ROUTES[kind][2],requested=sent,received=received,
                status=status,error=error,raw_b64=base64.b64encode(raw).decode(),raw_sha256=sha256(raw).hexdigest())

def verify_record(r):
    k=r["kind"];require(r["url"]==url(k) and r["docs"]==ROUTES[k][2],"bad source")
    require(datetime.fromisoformat(r["requested"])<=datetime.fromisoformat(r["received"]),"bad receipt clock")
    raw=base64.b64decode(r["raw_b64"],validate=True)
    require(len(raw)<=LIMIT and sha256(raw).hexdigest()==r["raw_sha256"],"raw data changes")
    return raw

def parse(r):
    raw=verify_record(r);require(r["status"]==200 and not r["error"],"public endpoint unavailable")
    d=json.loads(raw);require(d["retCode"]==0,"API response failure")
    return d["result"]

def evaluate(records):
    by={x["kind"]:x for x in records};require(len(by)==len(records),"duplicate capture")
    for r in records:verify_record(r)
    blocked=[k for k,r in by.items() if r["status"]!=200]
    if blocked or set(by)!=set(ROUTES):
        return dict(status="BLOCKED_PUBLIC_ACCESS",score_eligible=False,venue_admitted=False,
                attempted={k:r["status"] for k,r in by.items()},not_attempted=sorted(set(ROUTES)-set(by)),
                no_bypass=True)
    results={k:parse(r) for k,r in by.items()}
    instrument=results["instrument"]["list"]
    require(len(instrument)==1,"ambiguous instrument")
    x=instrument[0]
    require(x["symbol"]==SYMBOL and x["status"]=="Trading" and x["settleCoin"]=="USDT"
        and x["contractType"]=="LinearPerpetual","not active USDT perpetual")
    l=x["lotSizeFilter"];p=x["priceFilter"];lev=x["leverageFilter"]
    terms=dict(qty_step=dec(l["qtyStep"],positive=True),min_qty=dec(l["minOrderQty"],positive=True),
          min_notional=dec(l["minNotionalValue"],positive=True),tick_size=dec(p["tickSize"],positive=True),
          max_instrument_leverage=dec(lev["maxLeverage"],positive=True),funding_interval_m=x["fundingInterval"])
    risk=[]
    for t in results["risk"]["list"]:
        require(t["symbol"]==SYMBOL,"wrong risk symbol")
        risk.append(dict(id=t["id"],limit=dec(t["riskLimitValue"],positive=True),
                         mmr=dec(t["maintenanceMargin"],positive=True),imr=dec(t["initialMargin"],positive=True),
                         max_leverage=dec(t["maxLeverage"],positive=True),deduction=dec(t["mmDeduction"])))
    require(risk and not results["risk"].get("nextPageCursor"),"incomplete tier list")
    require(all(a["limit"]<b["limit"] for a,b in zip(risk,risk[1:])),"nonmonotone tiers")
    b=results["book"];require(b["s"]==SYMBOL and b["b"] and b["a"],"missing orderbook")
    bid,bq=map(dec,b["b"][0]);ask,aq=map(dec,b["a"][0]);require(0<bid<ask and min(bq,aq)>0,"bad book")
    t=results["ticker"]["list"][0];f=results["funding"]["list"][0]
    require(t["symbol"]==f["symbol"]==SYMBOL,"ticker/funding symbol mismatch")
    return dict(status="PUBLIC_TERMS_CANDIDATE_NOT_ADMITTED",score_eligible=False,venue_admitted=False,
                terms=terms,tiers=risk,book=dict(bid=bid,ask=ask,bid_qty=bq,ask_qty=aq,exchange_ts=b["ts"]),
                mark_price=dec(t["markPrice"],positive=True),funding=dict(rate=dec(f["fundingRate"]),settled_ms=f["fundingRateTimestamp"]),
                blockers=["official_fee_cross_check","historical_funding_mark_settlement","liquidation_exact_terms_and_runtime","venue_scope_approval"])

def main():
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--fetch",action="store_true")
    a=p.parse_args();root=Path(a.root)
    if a.fetch:
        root.mkdir(parents=True,exist_ok=False);records=[]
        for k in ROUTES:
            r=capture(k);records.append(r)
            (root/(k+".json")).write_text(canonical(r)+"\n")
            if r["status"] in (401,403,429,451) or r["status"]==0:
                break
    records=[json.loads((root/(k+".json")).read_text()) for k in ROUTES if (root/(k+".json")).is_file()]
    print(canonical(evaluate(records)))
if __name__=="__main__":main()
