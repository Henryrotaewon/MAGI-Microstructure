from datetime import datetime,timedelta,timezone
from decimal import Decimal
import json,unittest
from preflight import Blocked,Depth
from dot_public_upbit import upbit_quote,upbit_minute_fx
T=datetime(2026,12,29,0,0,3,tzinfo=timezone.utc)
def encode(x):return json.dumps(x).encode()
def ms(t):return int(t.timestamp()*1000)
def book():
 return {"market":"KRW-BTC","timestamp":ms(T-timedelta(seconds=1)),"level":0,
 "orderbook_units":[{"ask_price":101,"bid_price":100,"ask_size":10,"bid_size":10}]}
def quote(b=None,requested=T-timedelta(seconds=2),received=T-timedelta(milliseconds=500)):
 return upbit_quote(encode([book() if b is None else b]),"KRW-BTC",requested,received,T-timedelta(seconds=3),T)[0]
def candle():return {"market":"KRW-USDT","candle_date_time_utc":"2026-12-28T23:59:00","timestamp":ms(T-timedelta(seconds=4)),"trade_price":1345.25}
def fx(c):return upbit_minute_fx(encode(c),T-timedelta(seconds=2),T-timedelta(seconds=1),T)
class PublicEvidence(unittest.TestCase):
 def test_book_exact(self):
  q=quote();self.assertEqual(q.bids[0],(Decimal(100),Decimal(10)));self.assertEqual(q.symbol,"BTC/KRW")
 def test_request_before_signal(self):
  with self.assertRaises(Blocked):quote(requested=T-timedelta(seconds=4))
 def test_stale(self):
  b=book();b["timestamp"]=ms(T-timedelta(seconds=6))
  with self.assertRaises(Blocked):quote(b)
 def test_grouped(self):
  b=book();b["level"]=1
  with self.assertRaises(Blocked):quote(b)
 def test_crossed(self):
  b=book();b["orderbook_units"][0]["bid_price"]=101
  with self.assertRaises(Blocked):quote(b)
 def test_repeat_snapshot_budget(self):
  q=quote();d=Depth();s=T-timedelta(seconds=3)
  d.commit(d.plan(q,"buy",Decimal("1"),T,s))
  with self.assertRaises(Blocked):d.plan(quote(),"buy",Decimal("0.01"),T,s)
 def test_exact_fx(self):
  self.assertEqual(fx([candle()]).rate,Decimal("1345.25"))
 def test_no_missing_minute_fallback(self):
  c=candle();c["candle_date_time_utc"]="2026-12-28T23:58:00"
  with self.assertRaises(Blocked):fx([c])
 def test_current_incomplete(self):
  c=candle();c["candle_date_time_utc"]="2026-12-29T00:00:00"
  with self.assertRaises(Blocked):fx([c])
 def test_duplicate_fx(self):
  with self.assertRaises(Blocked):fx([candle(),candle()])
 def test_fx_last_trade_outside(self):
  c=candle();c["timestamp"]=ms(T)
  with self.assertRaises(Blocked):fx([c])
if __name__=="__main__":unittest.main()
