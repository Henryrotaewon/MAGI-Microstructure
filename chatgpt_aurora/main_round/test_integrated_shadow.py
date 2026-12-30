"""Controlled clock/public response fixtures on actual integrated runner."""
import json,base64,gzip,unittest
from datetime import timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from preflight import D,Blocked
from readiness_v2 import RoundWindow
from dot_slot_scheduler import REHEARSAL
from dot_integrated_shadow import Strategy,GapAwareScheduler
from dot_public_capture import Capture,url_for
from dot_forward_probe import candle_url,save_blob,MARKETS
from dot_fx_1251 import POLICY
from test_dot_slot_scheduler import T,FakeClock

class Integrated(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name)/"aurora-shadow-r1";self.w=RoundWindow(1,T,T+timedelta(hours=2),REHEARSAL)
        self.cl=FakeClock(T+timedelta(seconds=.1))
        self.bid=9900;self.ask=10000;self.depth=1000;self.rising=True
        self.s=GapAwareScheduler(self.root,self.w,clock=self.cl.clock,capture=self.cap,allow_one_holding=True)
        self.strategy=Strategy(self.s.runner,clock=self.cl.clock,candles=self.candles,capture=self.cap)
    def cap(self,a,v,k,m,timeout=4):
        if k!="book":return self.cl.capture(a,v,k,m,timeout)
        self.cl.sleep(.001);req=self.cl.at;self.cl.sleep(.2);recv=self.cl.at
        raw=json.dumps([dict(market=m,timestamp=int((req+timedelta(milliseconds=.1)).timestamp()*1000),level=0,
            orderbook_units=[dict(bid_price=self.bid,ask_price=self.ask,bid_size=self.depth,ask_size=self.depth)])]).encode()
        # Millisecond-rounded venue stamp may precede request by <1ms; actual request and receipt are retained.
        return a.save(Capture(v,k,m,url_for(v,k,m),req,recv,200,raw))
    def candles(self,root,cutoff):
        refs={};self.cl.sleep(.001);req=self.cl.at;self.cl.sleep(.2);recv=self.cl.at
        for m in MARKETS:
            rows=[]
            for i in range(48):
                at=(cutoff-timedelta(hours=48-i)).astimezone(timezone.utc);p=10000+i*100 if self.rising else 10000
                rows.append(dict(market=m,candle_date_time_utc=at.replace(tzinfo=None).isoformat(),
                    timestamp=int((at+timedelta(minutes=59)).timestamp()*1000),
                    opening_price=p,high_price=p,low_price=p,trade_price=p,candle_acc_trade_volume=100))
            raw=json.dumps(rows).encode()
            refs[m]=save_blob(root,dict(market=m,url=candle_url(m,cutoff),status=200,requested=req,received=recv,
                    raw_sha256=sha256(raw).hexdigest(),body=base64.b64encode(gzip.compress(raw,mtime=0)).decode()))
        return refs
    def start(self):
        self.s.run_next();self.cl.sleep(3)
    def buy(self):
        self.start();self.strategy.tick()
        self.assertEqual(len(self.s.runner.pending_fx()),2)
        p=self.strategy.inventory()["pos"]
        self.assertIsNotNone(p)
        return p
    def test_real_signal_single_ledger_and_restart(self):
        p=self.buy();state,head=self.s.runner.replay()
        self.assertGreater(p["qty"],D(0));self.assertLessEqual(p["qty"]*p["entry"],D(1000000))
        self.strategy=Strategy(self.s.runner,clock=self.cl.clock,candles=self.candles,capture=self.cap)
        self.cl.sleep(1);self.strategy.tick();self.assertEqual(self.s.runner.replay(),(state,head))
        self.assertEqual(len(list((self.root/"strategy_intents").glob("*.json"))),1)
        self.assertEqual(self.strategy.verify_intents(head)["fills"],1)
    def test_risk_trigger_partial_then_fresh_remainder_during_fx(self):
        p=self.buy();self.cl.sleep(6);self.bid=9500;self.ask=9600;self.depth=200
        out=self.strategy.tick();self.assertIsNotNone(out)
        self.assertIsNone(out[0]["post_fill"]["nav_krw"])
        held=self.strategy.inventory()["pos"];self.assertEqual(held["qty"],p["qty"]-D(20))
        self.assertGreater(len(self.s.runner.pending_fx()),2)
        self.strategy=Strategy(self.s.runner,clock=self.cl.clock,candles=self.candles,capture=self.cap)
        self.cl.sleep(6);self.depth=1000
        self.strategy.tick();self.assertIsNone(self.strategy.inventory()["pos"])
        self.assertIsNone(self.s.runner.host_rank_mdd()["rank_mdd_pct"])
        self.assertEqual(len(list((self.root/"exit_intents").glob("*.json"))),1)
        self.assertEqual(self.strategy.verify_intents(self.s.runner.replay()[1])["fills"],3)
    def test_missed_slot_records_null_and_later_slot(self):
        self.start();self.cl.at=T+timedelta(hours=1,seconds=10)
        m=self.s.run_next()["missed"];self.assertIsNone(m["nav_krw"]);self.assertEqual(m["nav_status"],"missed")
        self.cl.at=self.w.ends+timedelta(seconds=.5);self.s.run_next()
        rep=self.s.runner.host_rank_mdd(complete=True)
        self.assertIsNone(rep["rank_mdd_pct"]);self.assertEqual(rep["missing_nav"][0]["kind"],"hourly")
    def test_stale_hour_never_backfilled(self):
        self.start();self.cl.at=T+timedelta(minutes=3);self.strategy.tick()
        self.assertIsNone(self.strategy.inventory()["pos"])
        self.assertFalse(list((self.root/"strategy_intents").glob("*.json")))
    def test_intent_tamper_refused(self):
        self.buy();path=next((self.root/"strategy_intents").glob("*.json"))
        d=json.loads(path.read_text());d["cash"]="9";path.write_text(json.dumps(d))
        with self.assertRaises(Blocked):self.strategy.verify_intents(self.s.runner.replay()[1])
    def test_utc_capture_kst_replay_and_restart(self):
        self.rising=False;self.start()
        self.cl.at=self.cl.at.astimezone(timezone.utc)
        self.strategy.tick()
        head=self.s.runner.replay()[1]
        file=next((self.root/"strategy_intents").glob("*.json"))
        before=file.read_text();d=json.loads(before);self.assertTrue(d["cutoff"].endswith("+00:00"))
        self.assertEqual(self.strategy.verify_intents(head)["decisions"],1)
        self.cl.at=self.cl.at.astimezone(T.tzinfo)
        self.strategy=Strategy(self.s.runner,clock=self.cl.clock,candles=self.candles,capture=self.cap)
        self.strategy.tick()
        self.assertEqual(self.s.runner.replay()[1],head)
        self.assertEqual(file.read_text(),before)
        self.assertEqual(self.strategy.verify_intents(head)["decisions"],1)
    def test_no_signal_does_not_trade(self):
        self.rising=False;self.start();self.strategy.tick()
        self.assertIsNone(self.strategy.inventory()["pos"])
        self.assertEqual(len(list((self.root/"strategy_intents").glob("*.json"))),1)
if __name__=="__main__":unittest.main()
