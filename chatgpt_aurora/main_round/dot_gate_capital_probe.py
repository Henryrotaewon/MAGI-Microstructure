"""Non-scored funding-route rehearsal; execution from observed Upbit KRW book.
Only purchase arithmetic is verified with real quotes. No transfer is enabled
until Gate minimum deposit and source/destination route proof are verified.
No account/auth/private endpoint/order calls.
"""
from datetime import datetime,timedelta,timezone
from pathlib import Path
import argparse,json
from decimal import Decimal as D
from preflight import PaperLedger,SEED_KRW,Blocked,require
from readiness_v2 import canonical,common_fee
from durable_spot import state
from dot_public_capture import Archive,capture_public,book
from host_round_policy import HOST_TRANSFER_DURATION,check_transfer_policy
MARKET="KRW-USDT"
def now():return datetime.now(timezone.utc)
def acquire(archive,ref,signal,observed,qty="100"):
    signal=signal.astimezone(timezone.utc);observed=observed.astimezone(timezone.utc)
    q=book(archive,ref,signal,observed);require(q.symbol=="USDT/KRW" and q.venue=="upbit","wrong capital market")
    p=PaperLedger()
    gross,cost=p.spot(q,"buy",D(qty),common_fee("upbit","spot","KRW"),observed,signal,reason="non-scored capital arithmetic")
    require(gross>=5000,"minimum KRW order")
    require(p.balance("upbit","USDT")==D(qty) and p.balance("gate","USDT")==0,"capital creation error")
    return p,dict(gross_krw=gross,cost_krw=cost,remaining_krw=p.balance("upbit","KRW"),usdt=p.balance("upbit","USDT"),
                  source=ref,signal=signal,observed=observed,state=state(p),score_eligible=False)
def gate_lock(p,at,evidence,*,minimum_deposit=None,fixture=False):
    """Only synthetic isolated test can cross venue here. Production activation
    and real network deposit are expressly unavailable."""
    require(minimum_deposit is not None,"Gate minimum deposit not verified")
    require(fixture,"no live Gate corridor admission")
    amt=p.balance("upbit","USDT");fee=D(evidence["fee_qty"])
    require(amt-fee>=D(minimum_deposit),"destination minimum deposit")
    params=dict(src="upbit",dest="gate",asset="USDT",network="Tron",fee=fee,
               enabled=True,evidence=evidence,arrival=at+HOST_TRANSFER_DURATION)
    # host check expects normalized timestamp strings
    params=json.loads(canonical(params));check_transfer_policy(params,at)
    p.transfer("capital-demo","upbit","gate","USDT",amt,fee,at,at+HOST_TRANSFER_DURATION,
               network="Tron",evidence=evidence,enabled=True)
    require(p.inventory("USDT")==amt-fee and p.balance("gate","USDT")==0,"double count or early credit")
    return state(p)
def run(root):
    root=Path(root);root.mkdir(exist_ok=False);archive=Archive(root/"raw");signal=now()
    ref=capture_public(archive,"upbit","book",MARKET);observed=now();p,result=acquire(archive,ref,signal,observed)
    result.update(venue_admitted=False,minimum_gate_deposit=None,reverse_withdrawal_fee=None,
          internal_transfer_public_doc="https://www.gate.com/help/futures/guide1/22086/how-to-transfer-and-check-the-account-contract-balance-web-version",
          internal_transfer_fee_public_doc="https://www.gate.com/blog/what-is-funding-wallet-fee-networks-memos-and-cost-pitfalls",
          deposit_minimum_requires_account="https://www.gate.com/learn/articles/how-to-deposit-usdt-on-gate",
          source_fee_requires_fresh_check=True)
    try:gate_lock(p,observed,{},minimum_deposit=None)
    except Blocked as e:result["transfer_status"]="BLOCKED: "+str(e)
    else:raise AssertionError("unverified route accepted")
    result["locked"]=p.pending
    (root/"result.json").write_text(canonical(result)+"\n");return result
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root");a=p.parse_args();print(canonical(run(a.root)))
