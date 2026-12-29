from datetime import timedelta,timezone
from tempfile import TemporaryDirectory
from pathlib import Path
import json,unittest
from preflight import Blocked,D
from dot_public_capture import Capture,url_for
from dot_fx_grace import grace_fx
from dot_spot_runtime import CapturedSpot
from test_durable_spot import T,W

class TestFXGrace(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"aurora-shadow-r1"
        self.b=CapturedSpot(self.root,W)
    def fx(self,ref,receipt,*,venue="upbit",requested=None,minute_shift=0,status=200):
        start=ref.astimezone(timezone.utc).replace(second=0,microsecond=0)-timedelta(minutes=1)+timedelta(minutes=minute_shift)
        row=[dict(market="KRW-USDT",candle_date_time_utc=start.replace(tzinfo=None).isoformat(),
                  timestamp=int((start+timedelta(seconds=59)).timestamp()*1000),trade_price=1400)]
        c=Capture(venue,"fx","KRW-USDT",url_for(venue,"fx","KRW-USDT"),
                  requested or receipt-timedelta(seconds=1),receipt,status,json.dumps(row).encode(),
                  "" if status==200 else "HTTP "+str(status))
        return self.b.archive.save(c)
    def book(self,obs,*,old=False):
        t=obs-timedelta(seconds=8) if old else obs-timedelta(milliseconds=300)
        row=[dict(market="KRW-BTC",timestamp=int(t.timestamp()*1000),
             level=0,orderbook_units=[dict(bid_price=9900,ask_price=10000,bid_size=100,ask_size=100)])]
        return self.b.archive.save(Capture("upbit","book","KRW-BTC",url_for("upbit","book","KRW-BTC"),
                    obs-timedelta(seconds=1),obs-timedelta(milliseconds=100),200,json.dumps(row).encode()))
    def pending_start(self):
        return self.b.snapshot("start","start",T,T+timedelta(seconds=2),
                               signal=T-timedelta(seconds=1),books=[],fx=None)
    def test_after_minute_proper_fixed_rate(self):
        ref=T+timedelta(seconds=50);recv=T+timedelta(seconds=70)
        x=self.fx(ref,recv)
        self.assertEqual(grace_fx(self.b.archive,x,ref,recv).rate,D("1400"))
    def test_wrong_later_minute_rejected(self):
        ref=T+timedelta(seconds=50);recv=T+timedelta(seconds=70)
        x=self.fx(ref,recv,minute_shift=1)
        with self.assertRaises(Blocked):grace_fx(self.b.archive,x,ref,recv)
    def test_grace_limit(self):
        x=self.fx(T,T+timedelta(seconds=60))
        self.assertEqual(grace_fx(self.b.archive,x,T,T+timedelta(seconds=60)).rate,D("1400"))
        with self.assertRaises(Blocked):grace_fx(self.b.archive,x,T,T+timedelta(seconds=61))
    def test_receipt_future_invalid(self):
        x=self.fx(T,T+timedelta(seconds=15))
        with self.assertRaises(Blocked):grace_fx(self.b.archive,x,T,T+timedelta(seconds=14))
    def test_before_boundary_rejected(self):
        x=self.fx(T,T+timedelta(seconds=15),requested=T-timedelta(seconds=1))
        with self.assertRaises(Blocked):grace_fx(self.b.archive,x,T,T+timedelta(seconds=15))
    def test_fallback_cannot_override_primary(self):
        x=self.fx(T,T+timedelta(seconds=15))
        y=self.fx(T,T+timedelta(seconds=20),venue="bithumb")
        self.assertEqual(grace_fx(self.b.archive,x,T,T+timedelta(seconds=21),y).venue,"upbit")
    def test_fallback_after_failed_primary(self):
        x=self.fx(T,T+timedelta(seconds=15),status=403)
        y=self.fx(T,T+timedelta(seconds=20),venue="bithumb")
        result=grace_fx(self.b.archive,x,T,T+timedelta(seconds=21),y)
        self.assertEqual(result.primary_failure_evidence,x);self.assertEqual(result.venue,"bithumb")
    def test_pending_replay_and_append_only_settle(self):
        o,h=self.pending_start()
        self.assertEqual(o["nav_krw"],"5000000");self.assertIsNone(o["fx_krw_usdt"])
        self.assertEqual(o["fx_status"],"pending")
        before=self.b.journal.path.read_bytes();self.b=CapturedSpot(self.root,W)
        self.assertIn("start",self.b.pending_fx())
        with self.assertRaises(Blocked):self.b.provisional_mdd()
        recv=T+timedelta(seconds=50)
        out,head=self.b.settle_fx("fx1","start",self.fx(T,recv),recv)
        self.assertEqual(out["reference"],T.isoformat());self.assertEqual(out["finalized"],recv.isoformat())
        self.assertTrue(self.b.journal.path.read_bytes().startswith(before))
        self.assertEqual(self.b.pending_fx(),{})
        self.assertEqual(CapturedSpot(self.root,W).replay(head)[1],head)
        self.assertEqual(self.b.provisional_mdd()["provisional_mdd"],0)
        with self.assertRaises(Blocked):self.b.settle_fx("fx2","start",self.fx(T,recv),recv)
    def test_late_fx_never_finishes_mark(self):
        self.pending_start();before=self.b.journal.path.read_bytes()
        recv=T+timedelta(seconds=61)
        with self.assertRaises(Blocked):self.b.settle_fx("fx1","start",self.fx(T,recv),recv)
        self.assertEqual(self.b.journal.path.read_bytes(),before)
    def test_no_new_trade_until_grace_settled(self):
        self.pending_start();t=T+timedelta(seconds=4);x=self.book(t)
        with self.assertRaisesRegex(Blocked,"pending FX"):
            self.b.fill("fill",execution=x,books=[x],fx=None,quantity="1",side="buy",signal=t-timedelta(seconds=2),
                        observed=t,reason="shadow")
    def test_pending_fx_does_not_loosen_book_rule(self):
        self.pending_start();recv=T+timedelta(seconds=30)
        self.b.settle_fx("fx1","start",self.fx(T,recv),recv)
        t=T+timedelta(seconds=31);x=self.book(t,old=True)
        with self.assertRaises(Blocked):
            self.b.fill("fill",execution=x,books=[x],fx=None,quantity="1",side="buy",signal=t-timedelta(seconds=2),
                        observed=t,reason="shadow")
    def test_end_settlement_after_window_no_new_fill(self):
        self.pending_start();recv=T+timedelta(seconds=10)
        self.b.settle_fx("fx1","start",self.fx(T,recv),recv)
        h=T+timedelta(hours=1);t=h+timedelta(seconds=2)
        self.b.snapshot("hour","hourly",h,t,signal=h-timedelta(seconds=1),books=[],fx=self.fx(h,t))
        end=W.ends;t=end+timedelta(seconds=2)
        self.b.snapshot("end","end",end,t,signal=end-timedelta(seconds=1),books=[],fx=None)
        recv=end+timedelta(seconds=50)
        self.b.settle_fx("fx-end","end",self.fx(end,recv),recv)
        self.assertEqual(self.b.provisional_mdd(complete=True)["provisional_mdd"],0)
        with self.assertRaises(Blocked):
            x=self.book(recv)
            self.b.fill("late",execution=x,books=[x],fx=None,quantity="1",side="buy",
                signal=recv-timedelta(seconds=2),observed=recv,reason="late")
    def test_postfill_deferred_fixed_minute(self):
        self.pending_start();recv=T+timedelta(seconds=10)
        self.b.settle_fx("fx1","start",self.fx(T,recv),recv)
        t=T+timedelta(seconds=50);x=self.book(t)
        o,h=self.b.fill("fill",execution=x,books=[x],fx=None,quantity="1",side="buy",signal=t-timedelta(seconds=2),
                        observed=t,reason="shadow")
        self.assertIsNone(o["post_fill"]["fx_krw_usdt"])
        self.assertEqual(o["post_fill"]["observed"],t.isoformat())
        recv=T+timedelta(seconds=75)
        self.b.settle_fx("fx2","fill",self.fx(t,recv),recv)
        self.assertEqual(self.b.pending_fx(),{})
        self.assertGreater(self.b.provisional_mdd()["provisional_mdd"],0)
if __name__=="__main__":unittest.main()
