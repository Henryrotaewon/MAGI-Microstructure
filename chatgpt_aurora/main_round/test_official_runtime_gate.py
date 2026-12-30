from datetime import datetime,timedelta,timezone
from tempfile import TemporaryDirectory
from pathlib import Path
import unittest,json
from preflight import Blocked
from readiness_v2 import schedule
from host_runtime_gate import Gate,load_gate,FINAL_RULES,V4_SHA
from dot_spot_runtime import CapturedSpot
from dot_integrated_shadow import GapAwareScheduler
from dot_fx_1251 import POLICY
from dot_official_runner import summarize,select_round
from test_dot_slot_scheduler import FakeClock
COMMIT="a"*40
def approval(w):
    return dict(approved=True,mode="PAPER_ONLY",scope=["upbit_krw_spot"],code_commit=COMMIT,rounds=[1,2,3],rules_url=FINAL_RULES,
        v4_fixture_sha256=V4_SHA,approved_at="2026-12-29T00:00:00+09:00",host_approval_ref="https://example.invalid/test-fixture",
        independent_audit_commit="b"*40,rehearsal_run_id=1,preliminary_frozen=True,runtime_verified=True)
class OfficialGateTest(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory();self.addCleanup(t.cleanup);self.p=Path(t.name);self.w=schedule()[0]
    def test_absent_invalid_gate_refused(self):
        with self.assertRaises(Blocked):load_gate(self.p/"missing",COMMIT,self.w)
        with self.assertRaises(Blocked):CapturedSpot(self.p/"aurora-paper-r1",self.w)
        d=approval(self.w);d["approved"]=False
        with self.assertRaises(Blocked):CapturedSpot(self.p/"aurora-paper-r1",self.w,gate=Gate(COMMIT,d))
    def test_official_gate_scope_and_clock(self):
        a=approval(self.w);g=Gate(COMMIT,a)
        self.assertTrue(g.validate(self.w))
        with self.assertRaises(Blocked):Gate("c"*40,a).validate(self.w)
        self.assertEqual(select_round(self.w.starts-timedelta(minutes=5)),self.w)
        self.assertEqual(select_round(schedule()[1].starts),schedule()[1])
        self.assertIsNone(select_round(self.w.starts-timedelta(days=1)))
    def test_gated_open_and_late_cash_are_reviewable(self):
        g=Gate(COMMIT,approval(self.w));clock=FakeClock(self.w.starts+timedelta(minutes=2))
        s=GapAwareScheduler(self.p/"aurora-paper-r1",self.w,gate=g,clock=clock.clock,capture=clock.capture,allow_one_holding=True)
        m=s.run_next()["mark"];self.assertTrue(m["late_open_cash"])
        h=s.runner.replay()[1];out=summarize(s.runner,h,g)
        self.assertTrue(out["late_open_cash"]);self.assertTrue(out["requires_host_review"]);self.assertFalse(out["score_eligible"])
    def test_round_fresh_ledger_separate(self):
        for w in schedule():
            g=Gate(COMMIT,approval(w));r=CapturedSpot(self.p/f"aurora-paper-r{w.number}",w,gate=g)
            self.assertEqual(r.replay()[0]["balances"],[["upbit","KRW","5000000"]])
            self.assertFalse(summarize(r,r.replay()[1],g)["score_eligible"])
if __name__=="__main__":unittest.main()
