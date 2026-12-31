import json
from datetime import datetime
from unittest.mock import patch
import jeuni_main as j
T=datetime.fromisoformat("2027-01-03T10:00:00+09:00"); F=1400
def st():
 s=j.new_state("2027-01-03T09:00:00+09:00","2027-01-10T09:00:00+09:00");s["coins"]["upbit"]["BTC"]=100;s["coin_cost"]["upbit"]["BTC"]=100000;return s
def book(ts,sz=10000):
 return dict(asks=[(1000,sz)],bids=[(1100,sz)],recv_ts=ts,book_ts=ts,currency="KRW")
def trace(pair):
 s=st(); ev=[]; books=[book(T.timestamp()-.1),book(T.timestamp()),book(T.timestamp()-4.9),book(T.timestamp())]
 with patch.object(j,"now",return_value=T),patch.object(j.time,"time",return_value=T.timestamp()),patch.object(j,"get",side_effect=AssertionError("network prohibited")),patch.object(j,"fetch_book",side_effect=books if pair else None,return_value=book(T.timestamp())),patch.object(j,"log_event",side_effect=lambda e:ev.append(e)):
  if pair:result=j.try_arb_pair(s,"BTC","bithumb","upbit",F)
  else:result=j.spot_buy(s,"bithumb","BTC",100000,"audit",F) is not None
 return {"success":result,"fills":[[x["type"],x["book_recv_ts"]] for x in ev if x["type"] in ("buy","sell")],"event_sequence":[x.get("kind",x["type"]) for x in ev],"fill_snapshots":sum(x.get("kind")=="fill" for x in ev)}
a=trace(True);b=trace(False)
out=[{"name":"arb_actual_execution_pair_skew","status":"PASS" if a["success"] and a["fills"]==[["buy",T.timestamp()-.1],["sell",T.timestamp()]] else "FAIL","actual":a},{"name":"single_fill_snapshot","status":"PASS" if b["fill_snapshots"]==1 else "FAIL","actual":b},{"name":"each_arb_leg_fill_snapshot","status":"PASS" if a["fill_snapshots"]==len(a["fills"]) else "FAIL","expected":["buy","fill","sell","fill"],"actual":a}]
print(json.dumps(out,indent=2))
