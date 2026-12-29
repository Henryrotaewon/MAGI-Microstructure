from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json,unittest
from preflight import KST,Blocked,D
from readiness_v2 import RoundWindow,schedule
from dot_public_capture import Capture,url_for
from dot_slot_scheduler import Scheduler,REHEARSAL

T=datetime(2026,12,29,16,tzinfo=KST)
W=RoundWindow(1,T,T+timedelta(hours=1),REHEARSAL)
class FakeClock:
    def __init__(self,at):self.at=at;self.failures=0;self.calls=0;self.book_delay=1;self.stale=False
    def clock(self):return self.at
    def sleep(self,secs):self.at+=timedelta(seconds=secs)
    def capture(self,archive,venue,kind,market,timeout=4):
        self.calls+=1
        req=self.at
        if kind=="book":
            self.sleep(self.book_delay)
            mark=req-timedelta(seconds=8) if self.stale else req+timedelta(milliseconds=100)
            row=[dict(market=market,timestamp=int(mark.timestamp()*1000),level=0,orderbook_units=[
                      dict(bid_price=9900,ask_price=10000,bid_size=1000,ask_size=1000)])]
            return archive.save(Capture(venue,kind,market,url_for(venue,kind,market),req,self.at,200,json.dumps(row).encode()))
        self.sleep(1)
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
    def new(self,held=False):
        return Scheduler(self.root,W,clock=self.c.clock,sleep=self.c.sleep,capture=self.c.capture,allow_one_holding=held)
    def seed_holding(self):
        s=self.new(True);s.run_next()
        self.c.at=T+timedelta(seconds=10);signal=self.c.at
        self.c.sleep(.1)
        ref=self.c.capture(s.runner.archive,"upbit","book","KRW-BTC")
        at=self.c.at
        s.runner.fill("test-held",execution=ref,books=[ref],fx=None,quantity="1",side="buy",
                       signal=signal,observed=at,reason="shadow fixture")
        s.settle("test-held",at)
        return s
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
    def test_held_end_valuation(self):
        s=self.seed_holding();before=s.runner.replay()
        self.c.at=W.ends
        out=self.new(True).run_next()
        self.assertEqual(out["mark"]["kind"],"end")
        self.assertEqual(out["mark"]["observed"],(W.ends+timedelta(seconds=1)).isoformat())
        self.assertEqual(D(out["mark"]["nav_krw"]),D("4999880.100"))
        self.assertEqual(s.runner.replay()[0],before[0]) # valuation never trades
        self.assertFalse(out["score_eligible"])
        self.assertGreater(s.runner.provisional_mdd(complete=True)["provisional_mdd"],0)
    def test_default_cash_guard_blocks_existing_holding(self):
        self.seed_holding();self.c.at=W.ends
        with self.assertRaisesRegex(Blocked,"cash-only"):
            self.new().run_next()
    def test_late_held_book_no_backfill(self):
        s=self.seed_holding();before=s.runner.replay()
        self.c.book_delay=6;self.c.at=W.ends
        with self.assertRaisesRegex(Blocked,"missed slot book"):self.new(True).run_next()
        self.assertEqual(s.runner.replay(),before)
    def test_stale_held_book_no_mark(self):
        s=self.seed_holding();before=s.runner.replay()
        self.c.stale=True;self.c.at=W.ends
        with self.assertRaises(Blocked):self.new(True).run_next()
        self.assertEqual(s.runner.replay(),before)
    def test_official_window_prohibited(self):
        w=schedule()[0]
        with self.assertRaises(Blocked):Scheduler(self.root,RoundWindow(w.number,w.starts,w.ends,REHEARSAL))
    def test_overnight_daily_slot_grid(self):
        w=RoundWindow(1,T,T+timedelta(hours=17),REHEARSAL)
        s=Scheduler(self.root,w,clock=self.c.clock,sleep=self.c.sleep,capture=self.c.capture)
        slots=s.runner.due(w.ends)
        daily=[x for x in slots if x[0]=="daily"]
        self.assertEqual(len(daily),1)
        self.assertEqual((daily[0][1].hour,daily[0][1].minute),(7,30))
        self.assertEqual(len({at for _,at in slots}),len(slots))
    def test_no_wait_outside_bound(self):
        self.c.at=T-timedelta(seconds=200);s=self.new()
        with self.assertRaises(Blocked):s.run_next(180)
if __name__=="__main__":unittest.main()
