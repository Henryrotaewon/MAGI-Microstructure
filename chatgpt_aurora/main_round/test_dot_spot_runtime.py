from datetime import timedelta, timezone
from tempfile import TemporaryDirectory
from pathlib import Path
import json, unittest
from preflight import Blocked, D
from readiness_v2 import canonical, hash_row
from test_durable_spot import T,W
from dot_public_capture import Capture,url_for
from dot_spot_runtime import CapturedSpot

class TestCapturedSpot(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"aurora-shadow-r1";self.r=CapturedSpot(self.root,W)
        self.start=T+timedelta(seconds=2)
    def raw(self,kind,at,*,venue="upbit",qty=100,bid=9900,ask=10000,market=None,requested=None,received=None):
        m=market or ("KRW-BTC" if kind=="book" else "KRW-USDT")
        req=requested or at-timedelta(seconds=1);recv=received or at-timedelta(milliseconds=100)
        if kind=="book":
            obj=[dict(market=m,timestamp=int((recv-timedelta(milliseconds=100)).timestamp()*1000),
                      level=0,orderbook_units=[dict(bid_price=bid,ask_price=ask,bid_size=qty,ask_size=qty)])]
        else:
            minute=at.astimezone(timezone.utc).replace(second=0,microsecond=0)-timedelta(minutes=1)
            obj=[dict(market=m,candle_date_time_utc=minute.replace(tzinfo=None).isoformat(),
                      timestamp=int((minute+timedelta(seconds=59)).timestamp()*1000),trade_price=1400)]
        return self.r.archive.save(Capture(venue,kind,m,url_for(venue,kind,m),req,recv,200,json.dumps(obj).encode()))
    def snap(self,kind,slot,obs,books=None):
        return self.r.snapshot(kind+str(slot),kind,slot,obs,signal=slot-timedelta(seconds=1),
                               books=books or [],fx=self.raw("fx",obs))
    def begin(self):return self.snap("start",T,self.start)
    def trade(self,id,at,*,ref=None,qty="1",side="buy",books=None,fx_ref=None):
        ref=ref or self.raw("book",at)
        return self.r.fill(id,execution=ref,books=books if books is not None else [ref],fx=fx_ref or self.raw("fx",at),
                 quantity=qty,side=side,signal=at-timedelta(seconds=2),observed=at,reason="shadow fixture")
    def test_atomic_fill_and_restart(self):
        self.begin();t=T+timedelta(seconds=4);out,head=self.trade("buy",t)
        self.assertEqual(out["state"]["balances"],[["upbit","BTC","1"],["upbit","KRW","4989990.0000"]])
        self.assertEqual(D(out["post_fill"]["nav_krw"]),D("4999880.1000"))
        self.assertFalse(out["score_eligible"])
        self.assertEqual(CapturedSpot(self.root,W).replay(head),(out["state"],head))
        self.assertGreater(self.r.provisional_mdd()["provisional_mdd"],0)
    def test_no_start_blocks_fill(self):
        prior=self.r.replay()
        with self.assertRaises(Blocked):self.trade("buy",T+timedelta(seconds=4))
        self.assertEqual(self.r.replay(),prior)
    def test_no_partial_fill_on_bad_fx(self):
        self.begin();prior=self.r.replay()
        with self.assertRaises(Blocked):self.trade("buy",T+timedelta(seconds=4),fx_ref="sha256:"+"0"*64)
        self.assertEqual(self.r.replay(),prior)
    def test_mark_failure_does_not_commit_fill(self):
        self.begin();t=T+timedelta(seconds=4);ref=self.raw("book",t,qty=100)
        self.trade("buy",t,ref=ref,qty="10")
        # Another fresh book has sufficient ask depth for buy, but insufficient bid
        # depth to value all holdings afterward. Change the raw candidate fixture.
        t+=timedelta(seconds=2);ref=self.raw("book",t,qty=10)
        prior=self.r.replay()
        with self.assertRaises(Blocked):self.trade("buy2",t,ref=ref,qty="1")
        self.assertEqual(self.r.replay(),prior)
    def test_duplicate_command(self):
        self.begin();t=T+timedelta(seconds=4);self.trade("buy",t)
        prior=self.r.replay()
        with self.assertRaises(Blocked):self.trade("buy",t)
        self.assertEqual(self.r.replay(),prior)
    def test_capture_tamper_blocks_reopen(self):
        self.begin();t=T+timedelta(seconds=4);ref=self.raw("book",t);self.trade("buy",t,ref=ref)
        (self.root/"raw"/(ref[7:]+".json")).write_bytes(b"{}")
        with self.assertRaises(Blocked):CapturedSpot(self.root,W)
    def test_scope_upbit_only(self):
        self.begin();t=T+timedelta(seconds=4);ref=self.raw("book",t,venue="bithumb")
        with self.assertRaises(Blocked):self.trade("buy",t,ref=ref)
    def test_missing_hour_blocks_new_fills(self):
        self.begin();t=T+timedelta(hours=1,seconds=4)
        with self.assertRaises(Blocked):self.trade("buy",t)
    def test_slot_observation_time_preserved(self):
        o,_=self.begin()
        self.assertEqual(o["slot"],T.isoformat());self.assertEqual(o["observed"],self.start.isoformat())
        h=T+timedelta(hours=1);self.snap("hourly",h,h+timedelta(seconds=2))
        self.snap("end",W.ends,W.ends+timedelta(seconds=2))
        out=self.r.provisional_mdd(complete=True)
        self.assertEqual(out["provisional_mdd"],0);self.assertFalse(out["score_eligible"])
    def test_late_slot_not_backdated(self):
        with self.assertRaises(Blocked):self.snap("start",T,T+timedelta(seconds=6))
    def test_changed_output_even_if_rehashed_is_rejected(self):
        self.begin();self.trade("buy",T+timedelta(seconds=4))
        p=self.r.journal.path;rows=[json.loads(x) for x in p.read_text().splitlines()]
        rows[-1]["body"]["payload"]["output"]["post_fill"]["nav_krw"]="9999999"
        rows[-1]["hash"]=hash_row(rows[-1]["body"]);p.write_text("".join(canonical(x)+"\n" for x in rows))
        with self.assertRaises(Blocked):CapturedSpot(self.root,W)
    def test_below_minimum_order_rejected(self):
        self.begin();prior=self.r.replay()
        with self.assertRaisesRegex(Blocked,"below minimum"):
            self.trade("dust",T+timedelta(seconds=4),qty="0.1")
        self.assertEqual(self.r.replay(),prior)
    def test_dust_valuation_rejected(self):
        self.begin()
        with self.assertRaisesRegex(Blocked,"holding below"):
            self.trade("dust",T+timedelta(seconds=4),qty="0.5")
    def test_depth_budget_survives_reopen(self):
        self.begin();t=T+timedelta(seconds=4);ref=self.raw("book",t)
        self.trade("buy6",t,ref=ref,qty="6")
        self.r=CapturedSpot(self.root,W)
        self.trade("buy4",t,ref=ref,qty="4")
        prior=self.r.replay()
        with self.assertRaises(Blocked):self.trade("buy1",t,ref=ref,qty="1")
        self.assertEqual(self.r.replay(),prior)
    def test_before_signal_raw_blocked(self):
        self.begin();t=T+timedelta(seconds=4)
        ref=self.raw("book",t,requested=t-timedelta(seconds=3))
        with self.assertRaises(Blocked):self.trade("buy",t,ref=ref)
    def test_wrong_path_rejected(self):
        with self.assertRaises(Blocked):CapturedSpot(self.root.parent/"production",W)
if __name__=="__main__":unittest.main()
