"""Public official Upbit JSON document fallback (read-only). 
Browser tool renders response body; browser HTTP status is not asserted.
No hidden session state, private endpoint, network bypass, order API or
automatic score admission. Original browser observation clocks are immutable.
"""
import argparse,json,re
from datetime import datetime,timedelta
from hashlib import sha256
from pathlib import Path
from preflight import D,Depth,require,dec,age
from readiness_v2 import canonical,aware,common_fee,MinuteFX
from dot_public_upbit import upbit_quote,payload,utc_candle,millis
from dot_public_capture import url_for

SOURCE="official_public_browser_document"
SOURCE_REF="https://docs.upbit.com/kr/reference/list-orderbooks"
FX_REF="https://docs.upbit.com/kr/reference/list-candles-minutes"

def timing(e):
    requested,received=(datetime.fromisoformat(e[k]) for k in ("requested","received"))
    require(aware(requested)<=aware(received),"invalid browser acquisition clocks")
    return requested,received

def raw_document(root,e):
    require(e.get("source")==SOURCE and e.get("venue")=="upbit" and e.get("document_observation")=="rendered JSON"
            and e.get("http_status_observed") is None,"not a visible public document observation")
    market=e.get("market");kind=e.get("kind")
    require(isinstance(market,str) and re.fullmatch(r"KRW-[A-Z0-9]+",market),"invalid market")
    if kind=="book":require(e.get("url")==url_for("upbit","book",market),"not the exact official orderbook URL")
    elif kind=="fx":
        require(market=="KRW-USDT" and e.get("url") in (
          "https://api.upbit.com/v1/candles/minutes/1?market=KRW-USDT&count=2",url_for("upbit","fx",market)),
          "not the exact public minute URL")
    else:require(False,"unsupported document kind")
    name=e.get("raw_file");require(isinstance(name,str) and re.fullmatch(r"[a-z0-9_]+\.raw\.json",name),"invalid raw filename")
    raw=(Path(root)/name).read_bytes()
    require(len(raw)<=1024*1024 and sha256(raw).hexdigest()==e.get("raw_sha256"),"body hash mismatch")
    timing(e);return raw

def quote_from_document(root,e,*,signal,now):
    """For PAPER engine, signal must be a separately observed pre-request event;
    never use a post hoc manufactured signal or substitute processing time for
    the actual browser receipt. Replay can use the original event clocks;
    live use must supply its actual current time and reject stale payloads."""
    require(e.get("kind")=="book","not a book")
    raw=raw_document(root,e);requested,received=timing(e)
    return upbit_quote(raw,e["market"],requested,received,signal,now)[0]

def fx_original_from_document(root,e,*,reference,now):
    """Exact original completed 1m candle, same existing source parser.
    Browser adapter only uses the tested original path. If no eligible original
    candle, no finalization here; full 12:51 prior/successor policy needs its own
    raw query evidence and integration. Never replace with ticker/estimated FX."""
    require(e.get("kind")=="fx","not an FX document")
    raw=raw_document(root,e);requested,received=timing(e)
    reference,now=aware(reference),aware(now)
    boundary=reference.replace(second=0,microsecond=0);target=boundary-timedelta(minutes=1)
    require(boundary<=aware(requested)<=aware(received)<=now and reference<=now<=reference+timedelta(seconds=60),
            "original FX deadline or request clocks")
    matches=[]
    for row in payload(raw):
        if row.get("market")!="KRW-USDT":continue
        start=utc_candle(row["candle_date_time_utc"])
        if start==target:
            require(start<=millis(row["timestamp"])<boundary,"trade outside fixed minute")
            matches.append((start,dec(row["trade_price"],positive=True)))
    require(len(matches)==1,"fixed original minute unavailable; no ticker or substituted price")
    return MinuteFX("upbit",matches[0][1],matches[0][0],received,"sha256:"+sha256(raw).hexdigest())

def inspect(root,*,probe_intent):
    """REPLAY only: check contemporaneous data against original observed receipt.
    User-authorized probe intention is not a strategy signal; never execute,
    score, backfill or refresh position data from this historical sample."""
    root=Path(root);records=json.loads((root/"manifest.json").read_text());out=[];quotes={}
    for e in records:
        requested,received=timing(e)
        if e["kind"]=="book":
            q=quote_from_document(root,e,signal=probe_intent,now=received)
            age_ms=(q.receipt-q.venue_at).total_seconds()*1000
            out.append(dict(name=e["name"],market=q.symbol,requested=requested,received=received,venue_at=q.venue_at,
                            age_ms=int(round(age_ms)),levels=len(q.asks),best_bid=q.bids[0],best_ask=q.asks[0],
                            update_id=q.update_id,raw_sha256=e["raw_sha256"]))
            quotes[e["name"]]=q
        else:
            reference=received.replace(second=0,microsecond=0)
            fx=fx_original_from_document(root,e,reference=reference,now=received)
            out.append(dict(name=e["name"],market=e["market"],requested=requested,received=received,
                            reference=reference,selected_candle_open=fx.candle_open,
                            selected_candle_close=fx.candle_open+timedelta(minutes=1),rate_krw_usdt=fx.rate,
                            raw_sha256=e["raw_sha256"]))
    q1,q2=quotes["btc_1"],quotes["btc_2"]
    require(q2.venue_at>q1.venue_at and q2.receipt>q1.receipt and q2.update_id!=q1.update_id,"no independent update")
    # Independent book-based quantity arithmetic; no order/position mutation.
    qty=D("0.0002");buy=Depth().plan(q1,"buy",qty,q1.receipt,probe_intent)
    sell=Depth().plan(q2,"sell",qty,q2.receipt,probe_intent)
    fee=common_fee("upbit","spot","KRW").rate+D(".0005")
    return dict(source=SOURCE,probe_intent=probe_intent,records=out,distinct_btc_updates=True,
                example_buy_gross=buy[2],example_sell_gross=sell[2],example_cost_rate=fee,
                arithmetic_only=True,score_eligible=False,trade_executed=False,
                official_runtime_admitted=False,automatic_24h_browser_feed=False)
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root",type=Path);p.add_argument("--probe-intent",required=True)
    a=p.parse_args();print(canonical(inspect(a.root,probe_intent=datetime.fromisoformat(a.probe_intent))))
