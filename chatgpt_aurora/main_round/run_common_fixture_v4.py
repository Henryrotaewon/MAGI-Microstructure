"""Lean v4 update, historical v3 immutable; all inputs synthetic, PAPER only.
Run full for first comparison, or --delta-only for already submitted v3 results.
"""
import argparse,json
from pathlib import Path
from datetime import datetime,timedelta,timezone
from tempfile import TemporaryDirectory
from hashlib import sha256
from preflight import D, ZERO, SEED_KRW, PaperLedger, Quote, Blocked, require
from readiness_v2 import canonical, RoundWindow, nav_snapshots
from run_common_fixture_draft import run_spot,run_derivative,exact,final
from run_common_fixture_v2 import fx_case,mdd_case
from host_product_policy_1539 import Product
from host_domestic_policy_1548 import execution_cost,domestic_fee
from host_cost_policy_1626 import withdrawal_params,isolated_assessment,maintenance,DEFAULT_MMR,UNVERIFIED
from dot_public_capture import Archive,Capture,url_for
from dot_fx_1251 import select,prior_kind
LABEL="https://example.invalid/synthetic-fixture-only"
def source(at,**kw):return dict(official=True,url=LABEL,checked_at=at.isoformat(),**kw)
def unavailable(at,**kw):return dict(official=False,status="unavailable",reason="synthetic unavailability",url=LABEL,checked_at=at.isoformat(),**kw)
def equal(actual,expected,msg):require(actual==expected,msg)
def blocked(fn):
    try:fn()
    except Blocked:return True
    raise AssertionError("required rejection missing")
def fee_input(p,rate,at):
    basis=dict(basis="host_free_publicly_available_discount",execution_mode="paper_manual_equivalent",no_volume_or_token_discount=True) if p.quote=="KRW" else dict(basis="undiscounted_regular_market_taker")
    return source(at,product=p.json(),rate=rate,**basis)
def fee_case(c,base):
    out=[]
    for row in c["rows"]:
        p=Product(row["venue"],"SYNTH/"+row["quote"],row["kind"],row["quote"])
        f=execution_cost(p,fee_input(p,row["official_rate"],base),c["notional"],base)
        exact(f["standard_taker"],row["expected_standard"],"standard fee")
        exact(f["host_extra"],D(c["notional"])*D(c["extra_rate"]),"extra fee")
        exact(f["total"],row["expected_total"],"combined fee")
        out.append(dict(venue=p.venue,kind=p.kind,standard=f["standard_taker"],extra=f["host_extra"],total=f["total"]))
    return dict(rows=out)
def transfer_case(c,base):
    t=lambda s:base+timedelta(seconds=s)
    p=PaperLedger();a=c["asset"]
    def book(venue,price,seq,seconds):
        return Quote(venue,a+"/KRW","spot",seq,t(seconds),t(seconds+1),
                     ((D(price)-(D(1) if seq=="buy" else D(0)),D(c["depth"])),),((D(price)+(D(1) if seq=="sell" else D(0)),D(c["depth"])),))
    buy=book(c["src"],c["buy_price_krw"],"buy",0)
    prod=Product(c["src"],a+"/KRW","spot","KRW")
    p.spot(buy,"buy",D(c["qty"]),domestic_fee(prod,fee_input(prod,".0005",base),t(2)),t(2),t(-1))
    depart=t(c["depart_seconds"])
    e=dict(src=c["src"],dest=c["dest"],asset=a,network=c["network"],withdrawal_enabled=True,deposit_enabled=True,
           withdrawal_ref=LABEL,deposit_ref=LABEL,checked_at=depart.isoformat(),minimum_withdrawal=c["withdrawal_min"],
           minimum_deposit=c["deposit_min"],withdrawal_fee_unavailable=unavailable(depart,venue=c["src"],asset=a,network=c["network"]),
           asset_usdt_price=dict(asset=a,quote="USDT",venue=c["src"],verified=True,price=c["asset_usdt_price"],observed_at=depart.isoformat(),url=LABEL))
    args=dict(src=c["src"],dest=c["dest"],asset=a,network=c["network"],qty=c["qty"],at=depart)
    lock=withdrawal_params(evidence=e,**args)
    exact(lock["fee"],c["expected_fee_asset"],"fallback fee");exact(lock["net_qty"],c["expected_locked"],"net")
    equal(lock["evidence"]["host_fee_policy"]["status"],UNVERIFIED,"fallback marking")
    equal(lock["arrival"],t(c["arrival_seconds"]),"host 15m")
    p.transfer("case",c["src"],c["dest"],a,D(c["qty"]),lock["fee"],depart,lock["arrival"],network=c["network"],evidence=lock["evidence"],enabled=True)
    exact(p.balance(c["src"],a),0,"debit");exact(p.balance(c["dest"],a),0,"not arrived");exact(p.inventory(a),c["expected_locked"],"once")
    early=blocked(lambda:p.arrive("case",t(c["early_arrival_seconds"]),evidence="synthetic"))
    p.arrive("case",lock["arrival"],evidence="synthetic")
    p2=Product(c["dest"],a+"/KRW","spot","KRW");sell=book(c["dest"],c["sell_price_krw"],"sell",c["arrival_seconds"])
    gross,cost=p.spot(sell,"sell",lock["net_qty"],domestic_fee(p2,fee_input(p2,".0004",base),t(c["arrival_seconds"]+2)),t(c["arrival_seconds"]+2),t(c["arrival_seconds"]-1))
    exact(gross,c["expected_sell_gross"],"gross");exact(cost,c["expected_sell_cost"],"sale cost")
    src=p.balance(c["src"],"KRW");dest=p.balance(c["dest"],"KRW");cash=src+dest
    exact(src,c["expected_source_cash"],"src balance");exact(dest,c["expected_destination_cash"],"dest balance")
    final(cash,c["expected_final_cash_krw"],D(1),"final");final(cash-SEED_KRW,c["expected_pnl_krw"],D(1),"pnl")
    exact(p.inventory(a),0,"remaining inventory")
    e["official_withdrawal_fee"]=source(depart,venue=c["src"],asset=a,network=c["network"],fixed=c["official_zero_fee"],rate="0")
    zero=withdrawal_params(evidence=e,**args)
    exact(zero["fee"],c["official_zero_fee"],"official zero");exact(zero["net_qty"],c["expected_net_if_official_zero"],"official zero net")
    return dict(fee=lock["fee"],locked=lock["net_qty"],early_arrival_blocked=early,arrival_seconds=c["arrival_seconds"],
                fee_status=lock["evidence"]["host_fee_policy"]["status"],official_zero_net=zero["net_qty"],final_cash_krw=cash,pnl_krw=cash-SEED_KRW)
def margin_case(c,base):
    identity=dict(venue=c["price_venue"],symbol=c["symbol"],settle="USDT")
    u=unavailable(base,**identity);o=source(base,**identity,rate=c["official_mmr"],deduction=c["official_deduction"],
                formula="notional_times_rate_less_deduction",notional_min="0",notional_max="100000")
    k=dict(terms=dict(verified=True,trade_venue=c["trade_venue"],price_venue=c["price_venue"],symbol=c["symbol"],settle="USDT",
             mode="isolated_one_way",unit="1",lot="1",min_contracts="1",max_contracts="100",max_leverage=c["max_leverage"],
             url=LABEL,checked_at=base.isoformat()),at=base,requested_qty=c["qty"],leverage=c["leverage"],side=1,
          entry=c["entry"],mark=c["mark"],margin=c["margin"],accrued_funding=c["funding"],
          liquidation_fee=source(base,venue=c["price_venue"],symbol=c["symbol"],rate=c["liquidation_fee_rate"]),
          mark_evidence=dict(verified=True,venue=c["price_venue"],symbol=c["symbol"],kind="mark_price",mark=c["mark"],
                             observed_at=base.isoformat(),url=LABEL),
          funding_evidence=dict(verified=True,venue=c["price_venue"],symbol=c["symbol"],kind="no_settlement_due",amount=c["funding"],checked_at=base.isoformat(),url=LABEL),
          unavailable=u)
    a=isolated_assessment(**k);b=isolated_assessment(**k,official=o)
    exact(a["maintenance"]["notional"],c["expected_notional"],"mark notional")
    exact(a["maintenance"]["rate"],c["fallback_rate"],"MMR fallback")
    exact(a["maintenance"]["maintenance"],c["expected_fallback_maintenance"],"fallback maint")
    exact(b["maintenance"]["maintenance"],c["expected_official_maintenance"],"official maint")
    exact(a["liquidation_reserve"],c["expected_reserve"],"liquidation reserve");exact(a["margin_equity"],c["expected_equity"],"equity")
    equal(a["liquidation_trigger"],c["expected_fallback_trigger"],"fallback trigger");equal(b["liquidation_trigger"],c["expected_official_trigger"],"official trigger")
    equal(a["maintenance"]["status"],UNVERIFIED,"fallback status")
    scope=dict(trade_venue=c["trade_venue"],price_venue=c["price_venue"],symbol=c["symbol"],notional=c["expected_notional"],official=o,
               unavailable=u,prior_fallback=True,reported_at=c["published_at"])
    before=maintenance(at=datetime.fromisoformat(c["before_effective"]),**scope)
    after=maintenance(at=datetime.fromisoformat(c["effective"]),**scope)
    exact(before["rate"],c["expected_rate_before"],"before effective");exact(after["rate"],c["expected_rate_after"],"after effective")
    return dict(fallback_maintenance=a["maintenance"]["maintenance"],fallback_trigger=a["liquidation_trigger"],
                official_maintenance=b["maintenance"]["maintenance"],official_trigger=b["liquidation_trigger"],
                reserve=a["liquidation_reserve"],equity=a["margin_equity"],rate_before=before["rate"],rate_after=after["rate"])
def fx_final(c,base):
    out=[]
    with TemporaryDirectory() as root:
        archive=Archive(root)
        for scenario in c["scenarios"]:
            steps=[];frozen=None
            for row in scenario["steps"]:
                require(frozen is None,"fixture writes after final selection")
                when=base+timedelta(seconds=row["receive_s"]);kind=prior_kind(base) if row["kind"]=="prior" else row["kind"]
                rows=[]
                for offset,rate in zip(row["offsets"],row["rates"]):
                    st=(base+timedelta(minutes=offset-1)).astimezone(timezone.utc)
                    rows.append(dict(market="KRW-USDT",candle_date_time_utc=st.replace(tzinfo=None).isoformat(),
                                     timestamp=int((st+timedelta(seconds=30)).timestamp()*1000),trade_price=rate))
                ref=archive.save(Capture("upbit",kind,"KRW-USDT",url_for("upbit",kind,"KRW-USDT"),
                                          when-timedelta(milliseconds=100),when,200,json.dumps(rows).encode()))
                got=select(archive,ref,base,when,scenario["mode"])
                if row["expected_selection"] is None:
                    equal(got,None,"must not use noneligible FX");steps.append(dict(selection=None))
                else:
                    equal(got["selection"],row["expected_selection"],"selection");equal(got["selected_offset"],row["expected_offset"],"candle offset")
                    exact(got["fx_krw_usdt"],row["expected_rate"],"FX rate")
                    krw=got["fx_krw_usdt"]*D(c["settlement_amount_usdt"])
                    final(krw,row["expected_krw"],D(1),"converted amount")
                    frozen=dict(selection=got["selection"],offset=got["selected_offset"],rate=got["fx_krw_usdt"],converted_krw=krw)
                    steps.append(frozen)
            require(frozen is not None,"event not finalized");out.append(dict(name=scenario["name"],steps=steps))
    return dict(scenarios=out)
def mdd_final(c,base):
    rank=mdd_case(c["rank_case"],base)
    p=c["pending_case"];w=RoundWindow(1,base,base+timedelta(hours=p["duration_hours"]),"synthetic")
    obs=[(base+timedelta(hours=row["offset_h"]),row["kind"],D(row["nav_krw"]),D(row["fx"]) if row["fx"] else None) for row in p["observations"]]
    report,mdd=nav_snapshots(w,obs,complete=True,allow_pending_fx=True)
    exact(mdd,p["expected_mdd_pct"],"pending included MDD");equal(report[1]["fx_krw_usdt"],None,"pending flag retained")
    return dict(rank=rank,rank_mdd_pct=mdd,pending_included=True)
def run(path,delta_only=False):
    raw=Path(path).read_bytes();v=json.loads(raw)
    require(v["version"]=="AURORA-COMMON-20261230-v4-lean" and v["status"]=="HOST_REQUESTED_UPDATED_CHECKS","wrong version")
    require(D(v["initial_cash_krw"])==SEED_KRW and D(v["final_krw_tolerance"])==1,"seed or tolerance")
    base=datetime.fromisoformat(v["base_time"])
    ids=[x["id"] for x in v["retained_spot_cases"]+v["retained_derivative_cases"]+v["retained_fx_cases"]]
    equal(ids,v["baseline"]["retained_ids"],"baseline identities")
    require(len(set(ids+[x["id"] for x in v["delta_cases"]]))==15,"expected 15 unique cases")
    retained=[] if delta_only else ([run_spot(c,base,D(1),strict_exchange_skew=False) for c in v["retained_spot_cases"]]+
                                    [run_derivative(c,base,D(1)) for c in v["retained_derivative_cases"]]+
                                    [fx_case(c,base) for c in v["retained_fx_cases"]])
    handlers=dict(fee_table=fee_case,transfer=transfer_case,margin=margin_case,fx_selection=fx_final,mdd=mdd_final)
    delta=[dict(id=c["id"],passed=True,**handlers[c["op"]](c,base)) for c in v["delta_cases"]]
    return dict(version=v["version"],rules_version=v["rules_version"],fixture_sha256=sha256(raw).hexdigest(),
                retained_passed=len(retained),delta_passed=len(delta),self_passed=len(retained)+len(delta),delta_only=delta_only,
                independent_crosscheck_pending=True,score_eligible=False,results=retained+delta)
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("fixture",nargs="?",default=str(Path(__file__).with_name("common_fixture_v4_lean.json")));p.add_argument("--delta-only",action="store_true");a=p.parse_args();print(canonical(run(a.fixture,a.delta_only)))
