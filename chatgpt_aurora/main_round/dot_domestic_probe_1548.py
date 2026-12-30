"""Public domestic BTC/KRW book and isolated 5m fixture round-trip rehearsal.
No real account or coupon claim. No official admission; no actual capital move.
"""
import argparse,base64,json,time
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from pathlib import Path
from urllib.request import Request,build_opener
from urllib.error import HTTPError,URLError
from preflight import D,Blocked,Quote,PaperLedger,SEED_KRW,require,dec,Depth
from readiness_v2 import canonical
from dot_public_capture import NoRedirect
from host_product_policy_1539 import Product
from host_domestic_policy_1548 import domestic_fee,DOCS,DOMESTIC,POLICY
from durable_spot import state
URLS={
 "bithumb":{"book":"https://api.bithumb.com/v1/orderbook?markets=KRW-BTC"},
 "coinone":{"terms":"https://api.coinone.co.kr/public/v2/markets/KRW/BTC","book":"https://api.coinone.co.kr/public/v2/orderbook/KRW/BTC?size=16"},
 "digitalx":{"terms":"https://api.digitalx.miraeasset.com/v2/currencyPairs","book":"https://api.digitalx.miraeasset.com/v2/orderbook?symbol=btc_krw"}}
QTY=D(".0002")
def now():return datetime.now(timezone.utc)
def capture(venue,kind):
    requested=now();url=URLS[venue][kind];status=0;raw=b"";error=""
    try:
        with build_opener(NoRedirect).open(Request(url,headers={"Accept":"application/json"}),timeout=4) as r:
            status=r.status;raw=r.read(512*1024+1)
    except HTTPError as e:status=e.code;raw=e.read(512*1024+1);error=f"HTTP {status}"
    except (URLError,TimeoutError,OSError) as e:error=type(e).__name__
    require(len(raw)<=512*1024,"raw size")
    return dict(venue=venue,kind=kind,url=url,requested=requested.isoformat(),received=now().isoformat(),status=status,error=error,
        raw_b64=base64.b64encode(raw).decode(),raw_sha256=sha256(raw).hexdigest())
def raw(r):
    require(r["url"]==URLS[r["venue"]][r["kind"]],"unexpected URL")
    require(datetime.fromisoformat(r["requested"])<=datetime.fromisoformat(r["received"]),"clock reversal")
    data=base64.b64decode(r["raw_b64"],validate=True);require(sha256(data).hexdigest()==r["raw_sha256"],"hash mismatch")
    require(r["status"]==200 and not r["error"],"public API unavailable")
    return json.loads(data)
def terms(venue,record=None):
    if venue=="bithumb":return dict(min_order=D(5000),max_order=D(1000000000),lot=D(".00000001"),
       source="https://support.bithumb.com/hc/ko/articles/51036972377241")
    d=raw(record)
    if venue=="coinone":
        require(d["result"]=="success" and str(d["error_code"])=="0" and len(d["markets"])==1,"bad market")
        t=d["markets"][0];require((t["quote_currency"],t["target_currency"])==("KRW","BTC") and str(t["trade_status"])=="1" and str(t["maintenance_status"])=="0" and "market" in t["order_types"],"inactive market")
        return dict(lot=dec(t["qty_unit"],positive=True),min_qty=dec(t["min_qty"],positive=True),max_qty=dec(t["max_qty"],positive=True),
               min_order=dec(t["min_order_amount"],positive=True),max_order=dec(t["max_order_amount"],positive=True),
               source="https://docs.coinone.co.kr/reference/market")
    require(d["success"] is True,"Digital X terms failed")
    rows=[t for t in d["data"] if t["symbol"]=="btc_krw"];require(len(rows)==1,"market ambiguous");t=rows[0]
    require(t["status"]=="launched" and t["baseCurrency"]=="btc" and t["quoteCurrency"]=="krw","inactive market")
    require(t.get("minOrderValue") is not None and t.get("maxOrderValue") is not None,"order limits not published")
    return dict(min_order=dec(t["minOrderValue"],positive=True),max_order=dec(t["maxOrderValue"],positive=True),lot=None,
                source="https://docs.digitalx.miraeasset.com/")
def quotation(r,signal):
    d=raw(r);v=r["venue"];got=datetime.fromisoformat(r["received"]);req=datetime.fromisoformat(r["requested"])
    require(signal<req<=got,"post-signal book request required")
    if v=="bithumb":
        require(len(d)==1 and d[0]["market"]=="KRW-BTC","wrong Bithumb book");x=d[0]
        require(dec(x.get("level",0))==0,"grouped book")
        stamp=x["timestamp"];uid=str(stamp)
        bs=[(u["bid_price"],u["bid_size"]) for u in x["orderbook_units"]]
        ass=[(u["ask_price"],u["ask_size"]) for u in x["orderbook_units"]]
    else:
        if v=="coinone":
            require(d["result"]=="success" and str(d["error_code"])=="0" and d["quote_currency"]=="KRW" and d["target_currency"]=="BTC" and dec(d["order_book_unit"])==0,"wrong/grouped Coinone book")
            x=d;uid=str(x["id"])
        else:
            require(d["success"] is True,"Digital X quote unavailable");x=d["data"]
            # No published monotonic update id: conservative identical-depth reuse prohibition.
            uid=sha256(canonical([x["bids"],x["asks"]]).encode()).hexdigest()
        stamp=x["timestamp"];bs=[(u["price"],u["qty"]) for u in x["bids"]];ass=[(u["price"],u["qty"]) for u in x["asks"]]
    vt=datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(milliseconds=int(stamp))
    q=Quote(v,"BTC/KRW","spot",v+":"+uid,vt,got,
        tuple((dec(p,positive=True),dec(s,positive=True)) for p,s in bs),tuple((dec(p,positive=True),dec(s,positive=True)) for p,s in ass))
    q.validate(got,signal);return q
def evaluate(v,records,signals,checked_at):
    p=Product(v,"BTC/KRW","spot","KRW");f=dict(product=p.json(),rate=DOMESTIC[v],official=True,basis="host_free_publicly_available_discount",
        no_volume_or_token_discount=True,execution_mode="paper_manual_equivalent",url=DOCS[v],checked_at=checked_at)
    result=dict(product=p.json(),rate=DOMESTIC[v],fee_source=DOCS[v],score_eligible=False,venue_admitted=False,
        assumption="synthetic isolated 500만원 at one venue; actual public quotes; no real order or transfer",
        status={k:x["status"] for k,x in records.items()},
        remaining=["capital allocation/route and unified ledger","round scope approval"])
    try:
        t=terms(v,records.get("terms"));result["terms"]=t
        if t["lot"] is not None:require(QTY%t["lot"]==0,"lot invalid")
        else:result["remaining"].append("exact order quantity precision not published in currencyPairs")
        if t.get("min_qty") is not None:require(t["min_qty"]<=QTY<=t["max_qty"],"qty outside bounds")
        quotes=[quotation(records[k],datetime.fromisoformat(signals[k])) for k in ("buy","sell")]
        require(quotes[0].update_id!=quotes[1].update_id and quotes[1].venue_at>quotes[0].venue_at,"new book update not proven")
        b=PaperLedger();b.balances={(v,"KRW"):SEED_KRW}
        for k,q in zip(("buy","sell"),quotes):
            sig=datetime.fromisoformat(signals[k]);g=b.depth.plan(q,k,QTY,q.receipt,sig)[2]
            require(t["min_order"]<=g<=t["max_order"],"order notional outside bounds")
            fee=domestic_fee(p,f,q.receipt)
            b.spot(q,k,QTY,fee,q.receipt,sig,reason="non-scored domestic fee and public book rehearsal")
        result.update(calculations=json.loads(canonical(b.rows)),cash_after=b.balance(v,"KRW"),btc_after=b.balance(v,"BTC"),state=state(b),
             replay_ok=True,book_ids=[q.update_id for q in quotes],observed=[q.receipt for q in quotes])
    except (Blocked,KeyError,ValueError) as e:result["blocker"]=str(e)
    return result
def run(root,checked_at):
    root=Path(root);root.mkdir(exist_ok=False);out=[]
    for v in URLS:
        records={};signals={}
        if "terms" in URLS[v]:records["terms"]=capture(v,"terms")
        if not records or records["terms"]["status"]==200:
            for side in ("buy","sell"):
                signals[side]=now().isoformat();records[side]=capture(v,"book")
                if records[side]["status"]!=200:break
                time.sleep(.55)
        for k,r in records.items():(root/(v+"_"+k+".json")).write_text(canonical(r)+"\n")
        (root/(v+"_signals.json")).write_text(canonical(signals)+"\n")
        out.append(evaluate(v,records,signals,checked_at))
    (root/"result.json").write_text(canonical(out)+"\n");return out
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--checked-at",required=True);a=p.parse_args()
    print(canonical(run(a.root,a.checked_at)))
