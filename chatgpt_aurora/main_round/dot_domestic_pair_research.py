"""Forward-only simultaneous domestic quote research; no trades or capital.
Compare actual depth and all-in current fees before capital and rebalance costs.
The caller never treats a positive spread as realized P&L or product admission.
"""
import argparse,json
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from preflight import D,Depth,require,Blocked
from readiness_v2 import canonical
from dot_public_capture import Archive,capture_public,book
from dot_domestic_probe_1548 import capture,quotation,now
from host_product_policy_1539 import Product
from host_domestic_policy_1548 import execution_cost,DOMESTIC,DOCS
QTY=D(".0002")
def costs(q,side,signal,fee_checked):
    n=Depth().plan(q,side,QTY,q.receipt,signal)[2]
    p=Product(q.venue,"BTC/KRW","spot","KRW")
    ev=dict(product=p.json(),rate=DOMESTIC[q.venue],official=True,basis="host_free_publicly_available_discount",no_volume_or_token_discount=True,
            execution_mode="paper_manual_equivalent",url=DOCS[q.venue],checked_at=fee_checked)
    fee=execution_cost(p,ev,n,q.receipt)
    require(n>=5000,"below minimum")
    return dict(gross=n,fee=fee,total=n+fee["total"] if side=="buy" else n-fee["total"])
def evaluate(a,upbit_ref,coinone_record,signal,fee_checked):
    u=a.read(upbit_ref);q1=book(a,upbit_ref,signal,u.received);q2=quotation(coinone_record,signal)
    require(abs(q1.receipt-q2.receipt)<=timedelta(seconds=2),"pair receipt gap exceeds host limit")
    legs={}
    for buy,sell in ((q1,q2),(q2,q1)):
        c=costs(buy,"buy",signal,fee_checked);p=costs(sell,"sell",signal,fee_checked);net=p["total"]-c["total"]
        legs[buy.venue+"_buy_"+sell.venue+"_sell"]=dict(buy=c,sell=p,net_krw_before_rebalance=net,
                net_pct_before_rebalance=net/c["total"]*100)
    return dict(receive_gap_s=str(abs(q1.receipt-q2.receipt).total_seconds()),quantity=QTY,legs=legs,
                actual_quote_timestamps={q.venue:dict(venue_at=q.venue_at,received=q.receipt,quote_id=q.update_id) for q in (q1,q2)},
                score_eligible=False,product_admitted=False,trade_executed=False,
                requires_existing_inventory_and_cash=True,initial_purchase_and_rebalance_not_included=True)
def run(root,fee_checked):
    p=Path(root);p.mkdir(exist_ok=False);a=Archive(p/"raw");signal=now()
    with ThreadPoolExecutor(2) as pool:
        u=pool.submit(capture_public,a,"upbit","book","KRW-BTC")
        c=pool.submit(capture,"coinone","book")
        ur,cr=u.result(),c.result()
    (p/"coinone.json").write_text(canonical(cr)+"\n")
    (p/"input.json").write_text(canonical(dict(signal=signal,upbit_ref=ur,fee_checked=fee_checked))+"\n")
    try:result=evaluate(a,ur,cr,signal,fee_checked)
    except (Blocked,ValueError,KeyError) as e:result=dict(status="BLOCKED",reason=str(e),trade_executed=False,score_eligible=False)
    (p/"result.json").write_text(canonical(result)+"\n");return result
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");p.add_argument("--fee-checked-at",required=True);a=p.parse_args()
    print(canonical(run(a.root,a.fee_checked_at)))
