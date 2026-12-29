"""Legacy v1 draft adapter. Preserve historical strict guard; v2 uses common rule."""
from datetime import datetime,timedelta
from pathlib import Path
from hashlib import sha256
import argparse,json
from preflight import (D, ZERO, SEED_KRW, Blocked, PaperLedger, Quote, LinearTerms,
                       sync_pair, funding, liquidation_trigger, liquidation_credit, require)
from readiness_v2 import common_fee, execution_cost, final_krw, canonical

def exact(actual,expected,label):
    if D(actual)!=D(expected):raise AssertionError(f"{label}: actual {actual}, expected {expected}")

def final(actual,expected,tolerance,label):
    if abs(final_krw(actual)-final_krw(expected))>tolerance:
        raise AssertionError(f"{label}: rounded actual {actual}, expected {expected}")

def run_spot(case,base,tolerance,*,strict_exchange_skew=True):
    book=PaperLedger()
    def t(seconds):return base+timedelta(seconds=seconds)
    def q(ref):
        x=case["books"][ref]
        return Quote(x["venue"],"BTC/KRW","spot",ref,t(x["ts"]),t(x["receipt"]),
           ((D(x["bid"]),D(x["depth"])),),((D(x["ask"]),D(x["depth"])),))
    trace=[]
    # Rejected command must preserve cash, inventory, in-flight state, rows and consumed depth.
    def fingerprint():
        return (dict(book.balances),dict(book.pending),book.rows,
                {k:(v[0],dict(v[1])) for k,v in book.depth.current.items()})
    for a in case["actions"]:
        prev=fingerprint(); op=a["op"]; at=t(a["at"])
        try:
            detail={}
            if op=="spot":
                qt=q(a["book"])
                gross,cost=book.spot(qt,a["side"],D(a["qty"]),common_fee(qt.venue,"spot","KRW"),at,t(a["signal"]))
                exact(gross,a["gross"],"gross");exact(cost,a["cost"],"cost")
                detail={"gross":str(gross),"cost":str(cost)}
            elif op=="transfer":
                book.transfer(a["id"],a["src"],a["dest"],a["asset"],D(a["qty"]),D(a["fee"]),at,t(a["arrival"]),
                              network=a["network"],evidence=a["evidence"],enabled=a["enabled"])
            elif op=="arrival":
                book.arrive(a["id"],at,evidence=a["evidence"])
            elif op=="pair":
                sync_pair(q(a["left"]),q(a["right"]),at,t(a["signal"]),strict_exchange_skew=strict_exchange_skew)
            else:raise AssertionError("unknown fixture op "+op)
            if a.get("blocked"):raise AssertionError("expected rejection: "+op)
            if "locked" in a:
                locked=sum((x["amount"] for x in book.pending.values()),ZERO)
                exact(locked,a["locked"],"locked qty")
                detail["locked"]=str(locked)
            trace.append(dict(op=op,blocked=False,**detail))
        except Blocked as exc:
            if not a.get("blocked"):raise
            assert fingerprint()==prev, "rejected transaction mutated ledger"
            trace.append(dict(op=op,blocked=True,reason=str(exc)))
    balances={f"{v}/{a}":x for (v,a),x in book.balances.items() if x!=ZERO}
    assert set(balances)==set(case["expected_balances"]), f"wrong set of balances {balances}"
    for key,value in balances.items():exact(value,case["expected_balances"][key],key)
    cash=sum((v for k,v in balances.items() if k.endswith("/KRW")),ZERO)
    final(cash,case["expected_final_cash_krw"],tolerance,"final cash")
    if "expected_final_pnl_krw" in case:
        assert all(k.endswith("/KRW") for k in balances) and not book.pending
        final(cash-SEED_KRW,case["expected_final_pnl_krw"],tolerance,"final pnl")
    return {"id":case["id"],"balances":balances,"trace":trace,"passed":True}

def run_derivative(case,base,tolerance):
    c=case; op=c["op"]
    if op=="contracts":
        terms=LinearTerms("binance","binance","SYNTH/USDT",D(c["unit"]),D(c["lot"]),D(c["min"]),D(c["max"]),
                          D(c["max_leverage"]),D(c["mmr"]),base,"synthetic")
        qty=terms.quantity(D(c["requested"]),D(c["leverage"]),base)
        exact(qty,c["expected_quantity"],"contracts")
        out=dict(quantity=qty)
    elif op=="funding":
        amount=funding(c["side"],D(c["qty"]),D(c["mark"]),D(c["realized_rate"]))
        exact(amount,c["expected_usdt"],"funding usdt")
        final(amount*D(c["fx"]),c["expected_krw"],tolerance,"funding krw")
        out=dict(funding_usdt=amount,funding_krw=amount*D(c["fx"]))
    elif op=="liquidation":
        trigger=liquidation_trigger(c["side"],D(c["qty"]),D(c["entry"]),D(c["mark"]),D(c["margin"]),D(c["mmr"]),
                                    D(c["close_fee_rate"]),D(c["accrued_funding"]))
        assert trigger is c["expected_trigger"],"liquidation trigger"
        out=dict(trigger=trigger)
        if trigger:
            credit=liquidation_credit(D(c["settlement_credit_usdt"]),confirmed=c["settlement_confirmed"],evidence="synthetic")
            # Explicit fixture terms: allocate isolated margin and charge entry cost
            # from unallocated cash; credit is final after ALL funding/close costs.
            # Never subtract funding or close costs again.
            notional=D(c["entry"])*D(c["qty"])
            entry_cost=sum(execution_cost("binance","linear","USDT",notional),ZERO)
            exact(entry_cost,c["entry_cost_usdt"],"liquidation entry cost")
            cash=SEED_KRW-(D(c["margin"])+entry_cost-credit)*D(c["fx"])
            final(cash,c["expected_cash_krw"],tolerance,"liquidation final cash")
            final(cash-SEED_KRW,c["expected_pnl_krw"],tolerance,"liquidation pnl")
            out.update(final_cash_krw=cash,final_pnl_krw=cash-SEED_KRW,settlement_credit_usdt=credit)
    else:raise AssertionError("unknown derivative fixture op")
    return dict(id=c["id"],passed=True,reference_only=True,**out)

def run(path):
    raw=Path(path).read_bytes();data=json.loads(raw)
    require(data["status"]=="PROPOSAL_NOT_OFFICIAL","this tool is draft-only")
    require(D(data["initial_cash_krw"])==SEED_KRW,"bad seed")
    tolerance=D(data["final_krw_tolerance"])
    require(tolerance==D(1),"fixture comparison budget must be 1 KRW")
    base=datetime.fromisoformat(data["base_time"])
    cases=data["spot_cases"]+data["derivative_cases"]
    require(len({x["id"] for x in cases})==len(cases),"duplicate case id")
    results=[run_spot(c,base,tolerance) for c in data["spot_cases"]]+[
             run_derivative(c,base,tolerance) for c in data["derivative_cases"]]
    return dict(version=data["version"],fixture_sha256=sha256(raw).hexdigest(),draft_passed=len(results),
                official_fixture_pass=False,score_eligible=False,results=results)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("fixture",nargs="?",default=str(Path(__file__).with_name("common_fixture_draft.json")))
    print(canonical(run(p.parse_args().fixture)))
