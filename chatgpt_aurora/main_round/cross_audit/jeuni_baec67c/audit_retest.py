"""Independent, offline oracle tests of pinned Jeuni program. No trades or network."""
import importlib.util, contextlib, tempfile, copy, json, pathlib
from datetime import datetime, timedelta
from unittest.mock import patch
import jeuni_main as j

T=datetime.fromisoformat("2027-01-03T10:00:00+09:00")
BASE=T.replace(tzinfo=None)
FX=1400.0
out=[]
def run(name, expected, f, loc):
    try:
        actual=f()
        ok=actual==expected
        out.append(dict(name=name,status="PASS" if ok else "FAIL",expected=expected,actual=actual,code=loc))
    except Exception as e:
        out.append(dict(name=name,status="FAIL",expected=expected,actual=type(e).__name__+": "+str(e),code=loc))
def st():
    s=j.new_state("2027-01-03T09:00:00+09:00","2027-01-10T09:00:00+09:00")
    s["coins"]["upbit"]["BTC"]=100
    s["coin_cost"]["upbit"]["BTC"]=100000
    return s
def book(ts, ask=1000,bid=1100,sz=10000):
    return dict(asks=[(ask,sz)],bids=[(bid,sz)],recv_ts=ts,currency="KRW")
def lev(s):
    s["lev"]=dict(asset="BTC",side="long",margin=140000,entry=100,leverage=10,peak_pnl_pct=0,opened_at=(T-timedelta(hours=2)).isoformat(),last_funding=(T-timedelta(hours=2)).isoformat(),contracts=10,ctVal=1,fx_entry=FX)
    return s
def spot_age(age):
    with patch.object(j,"fetch_book",return_value=book(T.timestamp()-age)),patch.object(j.time,"time",return_value=T.timestamp()):
        return j.spot_buy(st(),"bithumb","BTC",100000,"audit",FX) is not None
def arb_stale():
    # Only first leg is older than 5s. Actual repeat queries are fresh; invalid initial pair must not be used.
    b=[book(T.timestamp()-6.5),book(T.timestamp()-4.9),book(T.timestamp()),book(T.timestamp())]
    with patch.object(j,"fetch_book",side_effect=b),patch.object(j.time,"time",return_value=T.timestamp()):
        return j.try_arb_pair(st(),"BTC","bithumb","upbit",FX)
def arb_requery():
    b=[book(T.timestamp()-0.1),book(T.timestamp()),book(T.timestamp()-4.9),book(T.timestamp())]
    with patch.object(j,"fetch_book",side_effect=b) as f,patch.object(j.time,"time",return_value=T.timestamp()):
        result=j.try_arb_pair(st(),"BTC","bithumb","upbit",FX)
    return [result,f.call_count]
def reused_book():
    s=st(); b=book(T.timestamp(),sz=1000)
    with patch.object(j,"fetch_book",return_value=b),patch.object(j.time,"time",return_value=T.timestamp()):
        a=j.spot_buy(s,"bithumb","BTC",100000,"audit",FX)
        c=j.spot_buy(s,"bithumb","BTC",100000,"audit",FX)
    return round((a or 0)+(c or 0),8)
def partial_nav():
    s=st(); s["coins"]["upbit"]["BTC"]=100
    with patch.object(j,"fetch_book",return_value=book(T.timestamp(),bid=1000,sz=10)):
        return j.equity(s,FX)>5000000
def forced_liq():
    s=lev(st()); events=[]
    with patch.object(j,"okx_swap_mark",return_value=80),patch.object(j,"settle_funding"),patch.object(j,"record_equity"),patch.object(j,"get",return_value={"data":[{"mmr":"0.004"}]}),patch.object(j,"log_event",side_effect=lambda e:events.append(e)):
        j.manage_lev(s,FX)
    return bool(events and (events[-1].get("price_source") != "okx_swap_mark" or ("liquidation_fee" in events[-1] and "settlement_basis" in events[-1])))
def one_leg_retry_state():
    s=st()
    with patch.object(j,"fetch_book",side_effect=[book(T.timestamp()),book(T.timestamp())]),patch.object(j.time,"time",return_value=T.timestamp()),patch.object(j,"spot_sell",side_effect=RuntimeError("offline")):
        j.try_arb_pair(s,"BTC","bithumb","upbit",FX)
    return [s["trades"],bool(s.get("pending_leg"))]
def funding_backfill_after_close():
    s=lev(st());events=[]
    def provider(url):
        if "funding-rate-history" in url: raise OSError("offline")
        if "position-tiers" in url:return {"data":[{"mmr":"0.004"}]}
        if "instruments" in url:return {"data":[{"lever":"20","ctVal":"1","lotSz":"1","minSz":"1"}]}
        if "market/books" in url:return {"data":[{"bids":[["95","100000","0","0"]],"asks":[["96","100000","0","0"]],"ts":str(int(T.timestamp()*1000))}]}
        raise AssertionError(url)
    with patch.object(j,"get",side_effect=provider),patch.object(j,"okx_swap_mark",return_value=95),patch.object(j,"record_equity"),patch.object(j,"log_event",side_effect=lambda e:events.append(e)):
        j.manage_lev(s,FX)
        assert s["lev"] is None
        with patch.object(j,"get",side_effect=lambda url: {"data":[{"fundingTime":str(int((T-timedelta(hours=1)).timestamp()*1000)),"fundingRate":"0.001","realizedRate":"0.001"}]} if "funding-rate-history" in url else {"data":[[str(int((T-timedelta(hours=1)).timestamp()*1000)),"100","100","100","100","1"]]}):
            j.settle_funding(s)
    return [e.get("type") for e in events].count("funding")
def funding_realized():
    s=lev(st())
    hist={"data":[{"fundingTime":str(int((T-timedelta(hours=1)).timestamp()*1000)),"fundingRate":"0.001","realizedRate":"0.002"}]}
    with patch.object(j,"get",side_effect=lambda url: hist if "funding-rate-history" in url else {"data":[[str(int((T-timedelta(hours=1)).timestamp()*1000)),"100","100","100","100","1"]]}):
        j.settle_funding(s)
    return 140000-s["lev"]["margin"]
def fx_late_original():
    # Original arrives before selection, after first 60 s; successor also present.
    candles=[{"candle_date_time_kst":(BASE-timedelta(minutes=1)).isoformat(),"trade_price":1400},{"candle_date_time_kst":BASE.isoformat(),"trade_price":1410}]
    with patch.object(j,"now",return_value=T+timedelta(seconds=65)),patch.object(j,"get",return_value=candles):
        return j.usdt_krw_eval(BASE)
def fx_prior_history():
    # Most recent API window has advanced; must ask for historical records via 'to'.
    requested=[]
    def get(url):
        requested.append(url)
        if "to=" not in url:return [{"candle_date_time_kst":(BASE+timedelta(minutes=20)).isoformat(),"trade_price":1450}]
        return [{"candle_date_time_kst":(BASE-timedelta(minutes=2)).isoformat(),"trade_price":1400}]
    with patch.object(j,"get",side_effect=get):
        return j._prior_candle_close(BASE)
def fee_no_hardcoded_fx():
    s=st()
    with patch.object(j,"fetch_book",return_value=book(T.timestamp(),bid=1000)):
        j.start_transfer(s,"coin","BTC","upbit","bithumb",50000,FX)
    return s["transfers"][0]["fee"]
def route_without_verification():
    s=st()
    with patch.object(j,"fetch_book",return_value=book(T.timestamp(),bid=1000)):
        return j.start_transfer(s,"cash","KRW","upbit","okx",50000,FX)
def lock_duration():
    s=st()
    with patch.object(j,"fetch_book",return_value=book(T.timestamp(),bid=1000)):
        j.start_transfer(s,"coin","BTC","upbit","bithumb",50000,FX)
    with patch.object(j,"now",return_value=T+timedelta(minutes=14,seconds=59)):j.process_transfers(s)
    pre=len(s["transfers"])
    with patch.object(j,"now",return_value=T+timedelta(minutes=15)):j.process_transfers(s)
    return [pre,len(s["transfers"])]
def late_hour():
    s=j.new_state("2027-01-03T09:00:00+09:00","2027-01-10T09:00:00+09:00")
    events=[]
    with patch.object(j,"now",return_value=T+timedelta(minutes=10)),patch.object(j,"log_event",side_effect=lambda e:events.append(e)):
        j.record_equity(s,FX)
    return [e["kind"] for e in events if e["type"]=="equity_snapshot"] + [e["missing"][0] for e in events if e["type"]=="eval_missing"]
def daily_fields():
    s=j.new_state("2027-01-03T09:00:00+09:00","2027-01-10T09:00:00+09:00")
    events=[]
    with patch.object(j,"now",return_value=T.replace(hour=7,minute=30)),patch.object(j,"log_event",side_effect=lambda e:events.append(e)):
        j.record_equity(s,FX)
    e=next(e for e in events if e.get("kind")=="daily_0730")
    return sorted(set(["fx_usdt_krw","peak_equity","drawdown_pct"])-set(e))
def pending_fx_mdd():
    s=j.new_state("2027-01-03T09:00:00+09:00","2027-01-10T09:00:00+09:00")
    s["last_fx"]=FX;s["cash"]["upbit"]-=100000
    events=[]
    with patch.object(j,"usdt_krw_eval",side_effect=ValueError("missing")),patch.object(j,"log_event",side_effect=lambda e:events.append(e)):
        j.record_equity(s)
    return [round(s["mdd_pct"],6),any("provisional" in str(e).lower() or "pending" in str(e).lower() for e in events)]
def opening_trace():
    s=j.new_state("2027-01-03T09:00:00+09:00","2027-01-10T09:00:00+09:00")
    events=[]
    with patch.object(j,"usdt_krw",return_value=FX),patch.object(j,"usdt_krw_eval",return_value=(FX,"original")),patch.object(j,"buy_initial_inventory",side_effect=lambda st,fx:st.update(inventory_bought=True)),patch.object(j,"maybe_open_lev"),patch.object(j,"try_arb_pair",return_value=False),patch.object(j,"log_event",side_effect=lambda e:events.append(e)):
        j.step(s)
    return [e.get("kind") for e in events if e.get("type")=="equity_snapshot"]
with tempfile.TemporaryDirectory() as tmp,patch.object(j,"HERE",tmp),patch.object(j,"STATE_PATH",tmp+"/state.json"),patch.object(j,"LEDGER_PATH",tmp+"/ledger.jsonl"),patch.object(j,"now",return_value=T),patch.object(j,"get",side_effect=AssertionError("unexpected network")),patch.object(j,"log_event",return_value=None):
    for age,expected in ((4.9,True),(5.0,True),(5.1,False),(60,False),(-1,False)):
        run("spot_recv_age_"+str(age),expected,lambda age=age:spot_age(age),"301-326")
    run("arb_oldest_quote_guard",False,arb_stale,"391-394")
    run("arb_actual_execution_pair_skew",[True,2],arb_requery,"404-409")
    run("same_snapshot_total_10pct",100.0,reused_book,"209-231,301-326")
    run("thin_depth_nav_invalid_not_full_best_bid",False,partial_nav,"241-252")
    run("liquidation_actual_exchange_settlement_not_mark_only",True,forced_liq,"546-608")
    run("failed_second_leg_durable_obligation",[1,True],one_leg_retry_state,"404-414,683-730")
    run("funding_backfill_after_position_closed",1,funding_backfill_after_close,"506-529,532-608")
    run("funding_realized_rate",2800.0,funding_realized,"516-528")
    run("evaluation_original_before_final_selection",(1400.0,"original"),fx_late_original,"778-799")
    run("prior_lookup_historical_boundary",1400.0,fx_prior_history,"805-820")
    run("transfer_fallback_uses_supplied_fx",2800.0,fee_no_hardcoded_fx,"419-451")
    run("unverified_cash_route_refused",False,route_without_verification,"419-451")
    run("transfer_15_min_lock",[1,0],lock_duration,"454-469")
    run("late_hour_not_labeled_hourly",["late","hourly"],late_hour,"290-296")
    run("daily_snapshot_required_fields",[],daily_fields,"281-284")
    run("pending_fx_mdd_and_marking",[2.0,True],pending_fx_mdd,"263-289")
    run("opening_start_snapshot_present",["start","hourly"],opening_trace,"683-730,855-884")
print(json.dumps(out,indent=2,ensure_ascii=False))
