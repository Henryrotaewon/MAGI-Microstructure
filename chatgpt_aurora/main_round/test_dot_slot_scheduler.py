from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json,unittest
from preflight import KST,Blocked
from readiness_v2 import RoundWindow,schedule
from dot_public_capture import Capture,url_for
from dot_slot_scheduler import Scheduler,REHEARSAL

T=datetime(2026,12,29,16,tzinfo=KST)
W=RoundWindow(1,T,T+timedelta(hours=1),REHEARSAL)
class FakeClock:
    def __init__(self,at):self.at=at;self.failures=0;self.calls=0
    def clock(self):return self.at
    def sleep(self,secs):self.at+=timedelta(seconds=secs)
    def capture(self,archive,venue,kind,market,timeout=4):
        self.calls+=1
        req=self.at;self.sleep(1)
        start=req.astimezone(timezone.utc).replace(second=0,microsecond=0)-timedelta(minutes=1)
        row=[dict(market=market,candle_date_time_utc=start.replace(tzinfo=None).isoformat(),
                   timestamp=int((start+timedelta(seconds=59)).timestamp()*1000),trade_price=1345)]
        status=403 if self.calls<=self.failures else 200
        return archive.save(Capture(venue,kind,market,url_for(venue,kind,market),req,self.at,status,
             json.dumps(row).encode(),"" if status==200 else "HTTP 403"))

class TestScheduler(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"aurora-shadow-r1";self.c=FakeClock(T-timedelta(seconds=2))
    def new(self):
        return Scheduler(self.root,W,clock=self.c.clock,sleep=self.c.sleep,capture=self.c.capture)
    def test_exact_and_end(self):
        s=self.new();out=s.run_next()
        self.assertEqual(out["mark"]["observed"],T.isoformat());self.assertEqual(out["mark"]["fx_status"],"pending")
        self.assertEqual(out["finalized"]["fx_krw_usdt"],"1345")
        self.assertFalse(out["score_eligible"]);self.assertEqual(s.runner.replay(out["head"])[1],out["head"])
        self.c.at=W.ends;out=self.new().run_next()
        self.assertEqual(out["mark"]["kind"],"end")
        self.assertEqual(s.runner.provisional_mdd(complete=True)["provisional_mdd"],0)
        self.assertTrue(s.run_next()["complete"])
    def test_missed_slot_never_backfills(self):
        self.c.at=T+timedelta(seconds=6);s=self.new()
        with self.assertRaisesRegex(Blocked,"missed slot"):s.run_next()
        self.assertEqual(len(s.runner.journal.replay()),1)
    def test_restart_pending_inside_grace(self):
        self.c.at=T;s=self.new();s.runner.snapshot("original","start",T,T+timedelta(microseconds=1),
                signal=T-timedelta(microseconds=1),books=[],fx=None)
        self.c.at=T+timedelta(seconds=15);r=self.new().run_next()
        self.assertTrue(r["recovered_pending"]);self.assertEqual(r["finalized"]["target"],"original")
    def test_retry_then_settle(self):
        self.c.failures=1;s=self.new();r=s.run_next()
        self.assertEqual(len(r["retries"]),1);self.assertEqual(s.runner.pending_fx(),{})
        self.assertEqual(len((self.root/"scheduler_attempts.jsonl").read_text().splitlines()),1)
    def test_expired_pending_no_retry(self):
        self.c.at=T;s=self.new();s.runner.snapshot("original","start",T,T+timedelta(microseconds=1),
                  signal=T-timedelta(microseconds=1),books=[],fx=None)
        self.c.at=T+timedelta(seconds=61)
        with self.assertRaises(Blocked):self.new().run_next()
        self.assertIn("original",s.runner.pending_fx());self.assertEqual(self.c.calls,0)
    def test_process_lease(self):
        s=self.new()
        with s.lease():
            with self.assertRaisesRegex(Blocked,"already running"):self.new().run_next()
    def test_official_window_prohibited(self):
        w=schedule()[0]
        with self.assertRaises(Blocked):Scheduler(self.root,RoundWindow(w.number,w.starts,w.ends,REHEARSAL))
    def test_no_wait_outside_bound(self):
        self.c.at=T-timedelta(seconds=200);s=self.new()
        with self.assertRaises(Blocked):s.run_next(180)
if __name__=="__main__":unittest.main()
