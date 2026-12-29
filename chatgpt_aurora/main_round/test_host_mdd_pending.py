from datetime import timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest
from preflight import D,Blocked
from readiness_v2 import nav_snapshots,HOST_MDD_RULES_VERSION
from test_durable_spot import T,W
import test_dot_spot_runtime as fixture_module
from dot_spot_runtime import CapturedSpot

class HostMDDTests(unittest.TestCase):
    def test_known_pending_nav_can_change_rank_mdd_but_not_fabricate_fx(self):
        rows=[(T,"start","5000000","1400"),(T+timedelta(hours=1),"hourly","4900000",None),
              (W.ends,"end","5040000","1400")]
        with self.assertRaises(Blocked):nav_snapshots(W,rows,complete=True)
        report,mdd=nav_snapshots(W,rows,complete=True,allow_pending_fx=True)
        self.assertEqual(mdd,D(2));self.assertIsNone(report[1]["fx_krw_usdt"])
        self.assertEqual(report[1]["nav_krw"],D(4900000))
        with self.assertRaises(Blocked):nav_snapshots(W,[rows[0],rows[-1]],complete=True,allow_pending_fx=True)
    def test_pending_high_water_included(self):
        rows=[(T,"start","5000000","1400"),(T+timedelta(hours=1),"hourly","6000000",None),
              (W.ends,"end","5400000","1400")]
        self.assertEqual(nav_snapshots(W,rows,complete=True,allow_pending_fx=True)[1],D(10))

class HostJournalTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixture_module.TestCapturedSpot();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.f=self.fixture
    def test_hold_after_grace_restart_and_continue(self):
        self.f.begin();t=T+timedelta(seconds=4);ref=self.f.raw("book",t,bid=9000,ask=10000)
        r=self.f.r
        out,head=r.fill("pending-buy",execution=ref,books=[ref],fx=None,quantity="1",
                         side="buy",signal=t-timedelta(seconds=2),observed=t,reason="fixture")
        before=r.journal.path.read_bytes()
        with self.assertRaises(Blocked):r.hold_fx("early","pending-buy",t+timedelta(seconds=60))
        m=r.host_rank_mdd()
        self.assertEqual(m["rules_version"],HOST_MDD_RULES_VERSION)
        self.assertGreater(m["rank_mdd_pct"],0);self.assertEqual(m["pending_count"],1)
        with self.assertRaises(Blocked):r.provisional_mdd()
        o,head=r.hold_fx("held","pending-buy",t+timedelta(seconds=60,microseconds=1))
        self.assertEqual(o["fx_status"],"pending_hold")
        self.assertTrue(r.journal.path.read_bytes().startswith(before))
        r=CapturedSpot(self.f.root,W);self.assertEqual(r.replay(head)[1],head)
        m=r.host_rank_mdd()
        self.assertEqual(m["held_count"],1);self.assertEqual(m["pending_count"],0)
        self.assertEqual(m["samples"][-1]["fx_status"],"pending_hold")
        self.assertIsNone(m["samples"][-1]["fx_krw_usdt"])
        self.assertEqual(m["rank_mdd_pct"],D("0.02038"))
        with self.assertRaises(Blocked):r.settle_fx("late","pending-buy","invalid",t+timedelta(seconds=61))
        self.f.r=r
        h=T+timedelta(hours=1);obs=h+timedelta(seconds=2)
        self.f.snap("hourly",h,obs,[self.f.raw("book",obs,bid=11000,ask=11100)])
        obs=W.ends+timedelta(seconds=2)
        self.f.snap("end",W.ends,obs,[self.f.raw("book",obs,bid=11000,ask=11100)])
        complete=r.host_rank_mdd(complete=True)
        self.assertEqual(complete["rank_mdd_pct"],D("0.02038"))
        self.assertEqual(complete["held_count"],1)

class HostSchedulerTests(unittest.TestCase):
    def test_expired_pending_scheduler_records_hold_without_historical_fetch(self):
        from dot_slot_scheduler import HostMDDShadowScheduler, REHEARSAL
        from readiness_v2 import RoundWindow
        from preflight import KST
        from datetime import datetime
        with TemporaryDirectory() as tmp:
            start=datetime(2026,12,30,2,tzinfo=KST)
            end=start+timedelta(hours=1);w=RoundWindow(1,start,end,REHEARSAL)
            root=Path(tmp)/"aurora-shadow-r1";clock=lambda:start+timedelta(seconds=61)
            def forbidden(*a,**kw):self.fail("expired FX must not be fetched")
            s=HostMDDShadowScheduler(root,w,clock=clock,capture=forbidden)
            s.runner.snapshot("start","start",start,start+timedelta(seconds=2),
                              signal=start-timedelta(microseconds=1),books=[],fx=None)
            o=s.run_next()
            self.assertTrue(o["recovered_pending"])
            self.assertEqual(o["held"]["fx_status"],"pending_hold")
            self.assertEqual(s.runner.pending_fx(),{})
            self.assertEqual(s.runner.host_rank_mdd()["held_count"],1)

if __name__=="__main__":unittest.main()
