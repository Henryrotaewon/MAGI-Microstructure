"""Gate BTC_USDT perpetual public evidence only, no auth/order calls.
No access-denial workarounds. No admission or simulated derivative execution.
"""
import argparse,base64,json
from datetime import datetime,timezone,timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener,Request
from urllib.error import HTTPError,URLError
from preflight import require,dec
from readiness_v2 import canonical
from dot_public_capture import NoRedirect

BASE="https://api.gateio.ws/api/v4/futures/usdt"
DOC="https://www.gate.com/docs/developers/apiv4/en/futures/"
FEE_DOC="https://www.gate.com/announcements/article/50390"
VIP0_PUBLISHED=dec("0.0005")
SYMBOL="BTC_USDT"
ROUTES={"contract":("/contracts/"+SYMBOL,{}),"risk":("/risk_limit_tiers",{"contract":SYMBOL}),
        "book":("/order_book",{"contract":SYMBOL,"limit":20,"with_id":"true"}),
        "funding":("/funding_rate",{"contract":SYMBOL,"limit":1})}
LIMIT=512*1024

def url(k):
    path,q=ROUTES[k];return BASE+path+("?" + urlencode(q) if q else "")

def capture(k):
    u=url(k);sent=datetime.now(timezone.utc);status=0;raw=b"";error=""
    try:
        with build_opener(NoRedirect).open(Request(u,headers={"Accept":"application/json","X-Gate-Size-Decimal":"1"}),timeout=8) as r:
            status=r.status;raw=r.read(LIMIT+1)
    except HTTPError as e:
        status=e.code;raw=e.read(LIMIT+1);error=f"HTTP {status}"
    except (URLError,TimeoutError) as e:error=type(e).__name__
    got=datetime.now(timezone.utc);require(len(raw)<=LIMIT,"response bound exceeded")
    return dict(kind=k,url=u,docs=DOC,requested=sent,received=got,status=status,error=error,
                raw_b64=base64.b64encode(raw).decode(),raw_sha256=sha256(raw).hexdigest(),size_decimal_header="1")

def verify(r):
    require(r["url"]==url(r["kind"]) and r["docs"]==DOC and r["size_decimal_header"]=="1","source mismatch")
    require(datetime.fromisoformat(r["requested"])<=datetime.fromisoformat(r["received"]),"clock mismatch")
    raw=base64.b64decode(r["raw_b64"],validate=True)
    require(len(raw)<=LIMIT and sha256(raw).hexdigest()==r["raw_sha256"],"evidence mismatch")
    return raw

def evaluate(records):
    by={r["kind"]:r for r in records};require(len(by)==len(records),"duplicate capture")
    for r in records:verify(r)
    if set(by)!=set(ROUTES) or any(r["status"]!=200 or r["error"] for r in records):
        return dict(status="BLOCKED_PUBLIC_ACCESS",score_eligible=False,venue_admitted=False,
                    attempted={k:r["status"] for k,r in by.items()},not_attempted=sorted(set(ROUTES)-set(by)))
    data={k:json.loads(verify(r)) for k,r in by.items()};c=data["contract"]
    require(c["name"]==SYMBOL and c["type"]=="direct" and c["status"]=="trading" and not c["in_delisting"],"wrong or unavailable product")
    terms=dict(multiplier=dec(c["quanto_multiplier"],positive=True),min_size=dec(c["order_size_min"],positive=True),
               max_size=dec(c["order_size_max"],positive=True),enable_decimal=c.get("enable_decimal"),
               tick=dec(c["order_price_round"],positive=True),max_leverage=dec(c["leverage_max"],positive=True),
               fee_candidate=dec(c["taker_fee_rate"]),funding_interval_s=c["funding_interval"],mark=dec(c["mark_price"],positive=True))
    tiers=[]
    for r in data["risk"]:
        require(r.get("contract",SYMBOL)==SYMBOL,"wrong tier contract")
        tiers.append(dict(tier=r["tier"],limit=dec(r["risk_limit"],positive=True),
          imr=dec(r["initial_rate"],positive=True),mmr=dec(r["maintenance_rate"],positive=True),
          maxleverage=dec(r["leverage_max"],positive=True),deduction=dec(r["deduction"]) if "deduction" in r else None))
    require(tiers and [t["tier"] for t in tiers]==list(range(1,len(tiers)+1)) and all(a["limit"]<b["limit"] for a,b in zip(tiers,tiers[1:])),"invalid tiers")
    require(all(0<t["mmr"]<=t["imr"]<=1 and t["deduction"] is not None and t["deduction"]>=0 for t in tiers),"missing or invalid tier deduction")
    b=data["book"];bid,bq=dec(b["bids"][0]["p"]),dec(b["bids"][0]["s"])
    ask,aq=dec(b["asks"][0]["p"]),dec(b["asks"][0]["s"])
    require(0<bid<ask and min(bq,aq)>0,"bad book")
    ref=by["book"];requested=datetime.fromisoformat(ref["requested"]);received=datetime.fromisoformat(ref["received"])
    published=datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(microseconds=int(b["update_us"]))
    require(requested<=received and timedelta(0)<=received-published<=timedelta(seconds=5),"stale/future book")
    f=data["funding"][0]
    require(datetime.fromisoformat(by["funding"]["received"])>=datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(seconds=int(f["t"])),"future funding")
    return dict(status="PUBLIC_TERMS_CANDIDATE_NOT_ADMITTED",score_eligible=False,venue_admitted=False,terms=terms,tiers=tiers,
                top_book=dict(bid=bid,ask=ask,bid_contracts=bq,ask_contracts=aq,exchange_ts=b.get("update")),
                historical_funding=dict(rate=dec(f["r"]),settled_s=f["t"]),
                candidate_fee_source=FEE_DOC,documented_vip0_taker=VIP0_PUBLISHED,fee_conflict=terms["fee_candidate"]!=VIP0_PUBLISHED,
                blockers=["official_fee_cross_check","contract_fee_field_conflict_if_any","funding_settlement_mark",
                 "liquidation_exact_terms_and_runtime","venue_scope_approval"])

def main():
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--fetch",action="store_true");a=p.parse_args();root=Path(a.root)
    if a.fetch:
        root.mkdir(parents=True,exist_ok=False)
        for k in ROUTES:
            r=capture(k);(root/(k+".json")).write_text(canonical(r)+"\n")
            if r["status"] in (401,403,429,451) or r["status"]==0:break
    print(canonical(evaluate([json.loads((root/(k+".json")).read_text()) for k in ROUTES if (root/(k+".json")).is_file()])))

def margin_arithmetic(terms,tiers,*,contracts,entry,mark,leverage,side,margin,accrued_funding,liquidation_fee):
    """Reference isolated-margin arithmetic only (no settlement/positions).
    Requires supplied fee; do not infer execution cost from a contract field."""
    n=dec(contracts,positive=True);entry=dec(entry,positive=True);mark=dec(mark,positive=True)
    require(terms["enable_decimal"] is False and n==n.to_integral_value(),"integer contracts only")
    require(dec(terms["min_size"])<=n<=dec(terms["max_size"]),"contract count out of range")
    qty=n*dec(terms["multiplier"],positive=True)
    notional=qty*mark;lev=dec(leverage,positive=True);fee=dec(liquidation_fee)
    require(side in (-1,1) and 0<=fee<1,"invalid side or fee")
    tier=next((r for r in tiers if notional<=dec(r["limit"])),None)
    require(tier is not None,"outside risk table")
    cap=min(dec(terms["max_leverage"]),dec(tier["maxleverage"]))
    require(1<=lev<=cap,"leverage exceeds tier")
    maintenance=notional*dec(tier["mmr"])-dec(tier["deduction"])
    require(maintenance>=0,"invalid maintenance")
    equity=dec(margin)+dec(accrued_funding)+side*qty*(mark-entry)
    close_reserve=notional*fee
    return dict(score_eligible=False,tier=tier["tier"],quantity=qty,notional=notional,
        required_maintenance=maintenance,close_reserve=close_reserve,margin_equity=equity,
        liquidation_trigger=equity<=maintenance+close_reserve)

if __name__=="__main__":main()
