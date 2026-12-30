"""Host-approved fee scope and documented isolated one-way arithmetic.
No official trade or runtime admission. Original public observations immutable.
"""
from decimal import Decimal as D
from preflight import require,dec
from readiness_v2 import canonical
from pathlib import Path
import json

SYMBOL="BTC_USDT"
FEE=D(".0005")
EXTRA=D(".0005")
LIQ=D(".00075")
APPROVAL="AURORA-HOST-GATE-FEE-FINAL-20261230-0854"
SOURCES=dict(host="https://app.notion.com/p/4441dd2a90778165a3e8ed35bfd69d78",
    circular="https://app.notion.com/p/4441dd2a90778148a25ae4397cb4d651",
    vip0="https://www.gate.com/announcements/article/50390",
    deductions="https://www.gate.com/help/futures/futures-logic/22079/futures-trading-fee-calculation",
    margin="https://www.gate.com/help/futures/futures/38042/maintenance-margin-calculation",
    initial="https://www.gate.com/help/futures/perpetual/22148",
    liquidation="https://www.gate.com/help/futures/futures-logic/22159/liquidation-process.")

def scope(venue,symbol,product,settle):
    require((venue,symbol,product,settle)==("gate",SYMBOL,"linear_perpetual","USDT"),"not host-confirmed Gate product")
def normal_execution_cost(*,venue,symbol,product,settle,notional):
    scope(venue,symbol,product,settle);n=dec(notional,positive=True)
    return dict(standard_taker=n*FEE,host_extra=n*EXTRA,total=n*(FEE+EXTRA),approval=APPROVAL)

def tiered_margin(notional,tiers):
    n=dec(notional,positive=True);remaining=n;last=D(0);progressive=D(0)
    require(bool(tiers),"missing live tier evidence")
    for i,t in enumerate(tiers,1):
        limit=dec(t["limit"],positive=True);mmr=dec(t["mmr"],positive=True)
        require(t["tier"]==i and limit>last and mmr<1,"bad tiers")
        progressive+=min(n-last,limit-last)*mmr
        if n<=limit:
            direct=n*mmr-dec(t["deduction"])
            require(progressive==direct,"tier deduction mismatch")
            return dict(tier=i,pure_maintenance=progressive,liquidation_reserve=n*LIQ,
                        total_maintenance=progressive+n*LIQ,tier_cap=dec(t["maxleverage"]))
        last=limit
    require(False,"notional exceeds published tiers")

def isolated_one_way(*,terms,tiers,contracts,entry,mark,leverage,side,margin_after_funding):
    require(terms["enable_decimal"] is False and type(contracts) is int and contracts>0,"integer contract scope")
    require(dec(terms["min_size"])<=contracts<=dec(terms["max_size"]),"contract quantity unavailable")
    q=contracts*dec(terms["multiplier"],positive=True);e=dec(entry,positive=True);m=dec(mark,positive=True)
    lev=dec(leverage,positive=True);require(side in (-1,1),"unsupported side")
    entryn=q*e;markn=q*m
    start=tiered_margin(entryn,tiers);current=tiered_margin(markn,tiers)
    require(1<=lev<=min(start["tier_cap"],dec(terms["max_leverage"])),"entry leverage not admitted")
    actual_margin=dec(margin_after_funding,positive=True)
    required_at_open=entryn/lev+entryn*LIQ
    equity=actual_margin+side*q*(m-e)
    trigger=equity<=current["total_maintenance"]
    # The documented bankruptcy price is an accounting reference, not an observed execution.
    bankruptcy=(e-side*actual_margin/q)/(1-side*LIQ)
    require(bankruptcy>0,"non-positive bankruptcy reference unsupported")
    return dict(score_eligible=False,venue_admitted=False,fee_scope_approved=True,quantity=q,
                initial_margin_formula=required_at_open,entry_fee=normal_execution_cost(venue="gate",symbol=SYMBOL,
                        product="linear_perpetual",settle="USDT",notional=entryn),
                maintenance=current,margin_equity=equity,liquidation_trigger=trigger,
                bankruptcy_reference=bankruptcy,bankruptcy_fee_reference=q*bankruptcy*LIQ,
                actual_liquidation_fill=None,actual_settlement=None,
                blockers=["funding_settlement_mark","actual_liquidation_and_ADL","capital_route","runtime"])

def real_terms_report(path):
    r=json.loads(Path(path).read_text())
    require(r["status"]=="PUBLIC_TERMS_CANDIDATE_NOT_ADMITTED","not archived public terms")
    a=normal_execution_cost(venue="gate",symbol=SYMBOL,product="linear_perpetual",settle="USDT",notional="1000")
    tiers=r["tiers"]
    # Verify every tier boundary and midpoint against the independent progressive sum.
    v=[]
    last=D(0)
    for t in tiers:
        limit=dec(t["limit"]);v.append(tiered_margin((last+limit)/2,tiers));v.append(tiered_margin(limit,tiers));last=limit
    return dict(fee_confirmation=APPROVAL,fee_scope_approved=True,fee_example_1000=a,
                documented_liquidation_rate=LIQ,contract_fee_field=r["terms"]["fee_candidate"],
                contract_fee_field_meaning="UNDETERMINED",tier_arithmetic_cases=len(v),tier_cases=v,
                official_product_admission=False,sources=SOURCES)

if __name__=="__main__":
    print(canonical(real_terms_report("gate_public_20261230/result.json")))
