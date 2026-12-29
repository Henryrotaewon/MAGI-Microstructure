import tempfile, unittest
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from test_dot_public_upbit import T,encode,book as raw_book,candle
from dot_public_capture import Archive,Capture,book,fx,url_for
from preflight import Blocked

class CaptureTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.a=Archive(self.tmp.name)
 def capture(self,venue,kind,data,status=200,requested=None,received=None):
  market="KRW-BTC" if kind=="book" else "KRW-USDT"
  c=Capture(venue,kind,market,url_for(venue,kind,market),
            requested or T-timedelta(seconds=2),received or T-timedelta(seconds=1),status,encode(data),
            "" if status==200 else "HTTP "+str(status))
  return self.a.save(c)
 def test_bithumb_book(self):
  r=self.capture("bithumb","book",[raw_book()])
  q=book(self.a,r,T-timedelta(seconds=3),T)
  self.assertEqual((q.venue,q.symbol,q.bids[0]),("bithumb","BTC/KRW",(Decimal(100),Decimal(10))))
 def test_raw_restore(self):
  r=self.capture("upbit","book",[raw_book()])
  self.assertEqual(self.a.read(r).raw,encode([raw_book()]))
  self.assertEqual(r,self.a.save(self.a.read(r)))
 def test_tamper(self):
  r=self.capture("upbit","book",[raw_book()])
  Path(self.tmp.name,r[7:]+".json").write_bytes(b"{}")
  with self.assertRaises(Blocked):self.a.read(r)
 def test_missing(self):
  with self.assertRaises(Blocked):self.a.read("sha256:"+"0"*64)
 def test_wrong_url(self):
  with self.assertRaises(Blocked):url_for("bithumb","order","KRW-BTC")
 def test_success_primary_overrides_fallback(self):
  p=self.capture("upbit","fx",[candle()])
  self.assertEqual(fx(self.a,p,T,"sha256:"+"0"*64).venue,"upbit")
 def test_fallback_after_http_error(self):
  p=self.capture("upbit","fx",{},403)
  b=self.capture("bithumb","fx",[candle()],requested=T-timedelta(milliseconds=900),received=T-timedelta(milliseconds=100))
  q=fx(self.a,p,T,b)
  self.assertEqual((q.venue,q.evidence,q.primary_failure_evidence),("bithumb",b,p))
 def test_missing_minute_not_proven_outage(self):
  p=self.capture("upbit","fx",[])
  b=self.capture("bithumb","fx",[candle()],requested=T-timedelta(milliseconds=900),received=T-timedelta(milliseconds=100))
  with self.assertRaises(Blocked):fx(self.a,p,T,b)
 def test_fallback_cannot_precede_primary(self):
  p=self.capture("upbit","fx",{},403)
  b=self.capture("bithumb","fx",[candle()])
  with self.assertRaises(Blocked):fx(self.a,p,T,b)
 def test_wrong_minute_failure(self):
  p=self.capture("upbit","fx",{},403,requested=T-timedelta(seconds=5))
  b=self.capture("bithumb","fx",[candle()],requested=T-timedelta(milliseconds=900),received=T-timedelta(milliseconds=100))
  with self.assertRaises(Blocked):fx(self.a,p,T,b)
 def test_failed_bithumb_book(self):
  p=self.capture("bithumb","book",{},403)
  with self.assertRaises(Blocked):book(self.a,p,T-timedelta(seconds=3),T)
if __name__=="__main__":unittest.main()
