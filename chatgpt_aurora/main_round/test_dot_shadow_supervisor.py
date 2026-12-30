import json,time,threading,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import timedelta
from preflight import Blocked
from readiness_v2 import canonical
from dot_slot_scheduler import PriorValuationShadowScheduler
from dot_spot_runtime import CapturedSpot
from dot_shadow_supervisor import Supervisor
from test_dot_slot_scheduler import T,W,FakeClock
class TestSupervisor(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"aurora-shadow-r1";self.meta=self.root.parent/"window.json"
        self.meta.write_text(canonical(dict(number=1,starts=W.starts,ends=W.ends,approval_ref=W.approval_ref)))
        self.r=CapturedSpot(self.root,W);self.anchor=self.r.replay()[1]
        self.clock=FakeClock(T+timedelta(milliseconds=10))
    def make(self,cap):
        def factory(root,w,**kw):
            return PriorValuationShadowScheduler(root,w,capture=cap,**kw)
        return Supervisor(self.root,self.meta,self.anchor,clock=self.clock.clock,scheduler_factory=factory)
    def test_fx_block_independent_heartbeat_and_replay(self):
        started=threading.Event();release=threading.Event();cycles=[]
        def capture(*args,**kwargs):
            started.set()
            if not release.wait(3):raise RuntimeError("test network stall")
            return self.clock.capture(*args,**kwargs)
        def heartbeat(at):
            cycles.append(at)
            if started.is_set():release.set()
        s=self.make(capture);report=s.run(.85,slot_interval=.05,fx_interval=.2,heartbeat=heartbeat)
        self.assertTrue(started.is_set());self.assertGreater(len(cycles),5)
        self.assertFalse(report["score_eligible"]);self.assertFalse(report["complete"])
        self.assertEqual(report["verification"]["pending_fx"],{})
        self.assertEqual(self.r.replay(report["final_local_head"])[1],report["final_local_head"])
        self.assertTrue((self.root/"supervisor_events.jsonl").is_file())
        # New process-style object must use independently published prior head;
        # a stale genesis anchor is rejected before any row is written.
        with self.assertRaises(Blocked):self.make(capture).run(.1)
    def test_duplicate_supervisor_excluded(self):
        a=self.make(self.clock.capture);b=self.make(self.clock.capture)
        with a.lease():
            with self.assertRaisesRegex(Blocked,"already active"):b.run(.1)
        self.assertEqual(self.r.replay()[1],self.anchor)
    def test_missed_slot_blocked_no_backfill(self):
        self.clock.at=T+timedelta(seconds=8)
        s=self.make(self.clock.capture);report=s.run(.25,slot_interval=.05,fx_interval=.2)
        self.assertIn("missed slot",report["slot_blocked"]);self.assertFalse(report["complete"])
        self.assertEqual(report["verification"]["rows"],1)
        self.assertEqual(self.r.replay()[1],self.anchor)
    def test_fx_error_retry_does_not_stop_slot_loop(self):
        attempts=[]
        def capture(*a,**kw):
            attempts.append(1)
            if len(attempts)==1:raise RuntimeError("network error")
            return self.clock.capture(*a,**kw)
        s=self.make(capture);report=s.run(.85,slot_interval=.05,fx_interval=.2)
        self.assertGreaterEqual(report["fx_errors"],1);self.assertGreaterEqual(len(attempts),2)
        self.assertEqual(report["verification"]["pending_fx"],{})
        self.assertIsNone(report["slot_blocked"])
