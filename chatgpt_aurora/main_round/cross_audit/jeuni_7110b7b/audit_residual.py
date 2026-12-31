"""New tests for residual risk in baec67c, no network, no live order."""
import json, tempfile
from datetime import datetime,timedelta
from unittest.mock import patch
import jeuni_main as j
T=datetime.fromisoformat("2027-01-03T10:00:00+09:00")
FX=1400.0
results=[]
def check(name,expected,fn,code):
    try:
        actual=fn()
        results.append(dict(name=name,expected=expected,actual=actual,status="PASS" if actual==expected else "FAIL",code=code))
    except Exception as e:
        results.append(dict(name=name,expected=expected,actual=str(e),status="FAIL",code=code))
def st():
    s=j.new_state("2027-01-03T09:00:00+09:00","2027-01-10T09:00:00+09:00")
    s["coins"]["upbit"]["BTC"]=100;s["coin_cost"]["upbit"]["BTC"]=100000
    return s
def book(*,emit=None,sz=1000):
    return {"asks":[(1000,sz)],"bids":[(1100,sz)],"recv_ts":T.timestamp(),"book_ts":T.timestamp() if emit is None else emit,"currency":"KRW"}
def stale_emission():
    with patch.object(j,"fetch_book",return_value=book(emit=T.timestamp()-60)):
        return j.spot_buy(st(),"bithumb","BTC",100000,"audit",FX) is not None
def depth_restart():
    s=st();b=book()
    with patch.object(j,"fetch_book",return_value=b):
        a=j.spot_buy(s,"bithumb","BTC",100000,"audit",FX)
        s=json.loads(json.dumps(s))
        c=j.spot_buy(s,"bithumb","BTC",100000,"audit",FX)
    return (a or 0)+(c or 0)
def two_pending_legs():
    s=st();s["coins"]["upbit"]["ETH"]=100;s["coin_cost"]["upbit"]["ETH"]=100000
    with patch.object(j,"fetch_book",return_value=book(sz=10000)),patch.object(j,"spot_sell",return_value=None):
        j.try_arb_pair(s,"BTC","bithumb","upbit",FX)
        j.try_arb_pair(s,"ETH","bithumb","upbit",FX)
    return [s["trades"],sorted(x["asset"] for x in s.get("pending_leg",[]))]
def fill_evaluations():
    s=st();s["inventory_bought"]=True;ev=[]
    with patch.object(j,"usdt_krw",return_value=FX),patch.object(j,"usdt_krw_eval",return_value=(FX,"original")),patch.object(j,"fetch_book",return_value=book(sz=100000)),patch.object(j,"maybe_open_lev"),patch.object(j,"log_event",side_effect=lambda e:ev.append(e)):
        j.step(s)
    fills=sum(x["type"] in ("buy","sell") for x in ev)
    evaluations=sum(x.get("kind")=="fill" for x in ev)
    return [fills,evaluations,fills==evaluations]
def pending_multi():
    s=st();s["pending_funding"]=[{"asset":"BTC","side":"long","contracts":10,"ctVal":1,"from":(T-timedelta(hours=3)).isoformat(),"to":T.isoformat(),"fx":FX}]
    ev=[];h1={"fundingTime":str(int((T-timedelta(hours=2)).timestamp()*1000)),"realizedRate":"0.001"};h2={"fundingTime":str(int((T-timedelta(hours=1)).timestamp()*1000)),"realizedRate":"0.001"}
    def provider(hist):
        return lambda url:{"data":hist} if "funding-rate-history" in url else {"data":[[h1["fundingTime"],"100","100","100","100","1"],[h2["fundingTime"],"100","100","100","100","1"]]}
    with patch.object(j,"log_event",side_effect=lambda e:ev.append(e)):
        with patch.object(j,"get",side_effect=provider([h1])):j.settle_pending_funding(s)
        with patch.object(j,"get",side_effect=provider([h1,h2])):j.settle_pending_funding(s)
    return len(ev)
def pending_restart():
    s=st();s["pending_funding"]=[{"asset":"BTC","side":"long","contracts":10,"ctVal":1,"from":(T-timedelta(hours=2)).isoformat(),"to":T.isoformat(),"fx":FX}]
    event={"fundingTime":str(int((T-timedelta(hours=1)).timestamp()*1000)),"realizedRate":"0.001"}
    def provider(url):return {"data":[event]} if "funding-rate-history" in url else {"data":[[event["fundingTime"],"100","100","100","100","1"]]}
    initial=s["cash"]["okx"]
    with patch.object(j,"get",side_effect=provider):
        # Equivalent to persisted post-event/pre-removal checkpoint: log_event saves state before queue removal.
        persisted=[]
        def checkpoint(ev):persisted.append(json.loads(json.dumps(s)))
        with patch.object(j,"log_event",side_effect=checkpoint):j.settle_pending_funding(s)
        s=persisted[-1]
        with patch.object(j,"log_event"):j.settle_pending_funding(s)
    return initial-s["cash"]["okx"]
def current_mark_fallback():
    s=st();s["pending_funding"]=[{"asset":"BTC","side":"long","contracts":10,"ctVal":1,"from":(T-timedelta(hours=2)).isoformat(),"to":T.isoformat(),"fx":FX}]
    event={"fundingTime":str(int((T-timedelta(hours=1)).timestamp()*1000)),"realizedRate":"0.001"}
    def provider(url):
        if "funding-rate-history" in url:return {"data":[event]}
        raise OSError("historical mark unavailable")
    initial=s["cash"]["okx"]
    with patch.object(j,"get",side_effect=provider),patch.object(j,"okx_swap_mark",return_value=150):
        j.settle_pending_funding(s)
    return [initial-s["cash"]["okx"],len(s["pending_funding"])]
with tempfile.TemporaryDirectory() as tmp,patch.object(j,"HERE",tmp),patch.object(j,"STATE_PATH",tmp+"/state.json"),patch.object(j,"LEDGER_PATH",tmp+"/ledger.jsonl"),patch.object(j,"now",return_value=T),patch.object(j.time,"time",return_value=T.timestamp()),patch.object(j,"get",side_effect=AssertionError("network prohibited")),patch.object(j,"log_event"):
    check("exchange_emission_60s_received_now",False,stale_emission,"353-355")
    check("depth_cap_after_json_restart",100.0,depth_restart,"241-248")
    check("two_one_leg_obligations_retained",[2,["BTC","ETH"]],two_pending_legs,"427-468,859-885")
    # Multiple trades in a cycle must each produce a fill snapshot. Normalize boolean only, preserve actual count separately.
    check("every_spot_fill_snapshot",True,lambda:fill_evaluations()[2],"347-406,886-894")
    check("pending_funding_multi_settlements",2,pending_multi,"581-609")
    check("pending_funding_restart_exactly_once",1400.0,pending_restart,"581-609,62-80")
    check("historical_mark_missing_preserve_pending",[0.0,1],current_mark_fallback,"593-609")
print(json.dumps(results,ensure_ascii=False,indent=2))
