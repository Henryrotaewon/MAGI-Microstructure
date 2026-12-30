"""Risk reduction must not be blocked by missing valuation; never score a gap."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from preflight import D, Blocked
from readiness_v2 import canonical
from dot_fx_1251 import POLICY
from dot_spot_runtime import CapturedSpot
from round_entrypoint import verify_shadow
from test_dot_slot_scheduler import T,REHEARSAL
from readiness_v2 import RoundWindow
W=RoundWindow(1,T,T+timedelta(hours=2),REHEARSAL)
import test_dot_spot_runtime as fixtures

class RiskReductionTest(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)/"aurora-shadow-r1"
        self.r=CapturedSpot(self.root,W)
        self.meta=self.root.parent/"window.json"
        self.meta.write_text(canonical(dict(number=W.number,starts=W.starts,ends=W.ends,approval_ref=W.approval_ref)))
        self.r.snapshot("opening","start",T,T+timedelta(seconds=2),
                        signal=T-timedelta(seconds=1),books=[],fx=None,valuation_policy=POLICY)
    def raw(self,at,**kw):
        return fixtures.TestCapturedSpot.raw(self,"book",at,**kw)
    def fill(self,id,at,ref,side,qty,risk=False):
        return self.r.fill(id,execution=ref,books=[ref],fx=None,quantity=qty,side=side,
            signal=at-timedelta(seconds=2),observed=at,reason="independent PAPER risk test",
            valuation_policy=POLICY,risk_reduction=risk)
    def buy(self):
        t=T+timedelta(seconds=4)
        return self.fill("buy",t,self.raw(t,qty=100),"buy","10")
    def test_partial_sell_thin_remaining_bid_durable_and_no_rank(self):
        self.buy()
        t=T+timedelta(seconds=8);ref=self.raw(t,qty=20)
        before=self.r.replay()
        with self.assertRaisesRegex(Blocked,"insufficient unused depth"):
            self.fill("normal_sell",t,ref,"sell","2")
        self.assertEqual(self.r.replay(),before)
        out,head=self.fill("risk_sell",t,ref,"sell","2",True)
        self.assertIn(["upbit","BTC","8"],out["state"]["balances"])
        self.assertIsNone(out["post_fill"]["nav_krw"])
        self.assertEqual(out["post_fill"]["nav_status"],"missed")
        self.r=CapturedSpot(self.root,W);self.assertEqual(self.r.replay(head),(out["state"],head))
        with self.assertRaises(Blocked):
            self.fill("same_book",t,ref,"sell","1",True)
        later=t+timedelta(seconds=2)
        done,h=self.fill("risk_rest",later,self.raw(later,qty=100),"sell","8",True)
        self.assertIn(["upbit","BTC","0"],done["state"]["balances"])
        self.assertGreater(D(done["post_fill"]["nav_krw"]),0)
        report=verify_shadow(self.root,self.meta,h)
        self.assertFalse(report["complete"]);self.assertIsNone(report["rank_mdd"]["rank_mdd_pct"])
        self.assertEqual(report["rank_mdd"]["missing_nav"][0]["id"],"risk_sell")
        self.assertEqual(report["rank_mdd"]["missing_nav"][0]["fx_status"],"pending")
        self.assertIn("risk_sell",self.r.pending_fx())
    def test_overdue_hour_does_not_block_valid_reduction(self):
        self.buy();t=T+timedelta(hours=1,seconds=7);ref=self.raw(t,qty=100)
        with self.assertRaisesRegex(Blocked,"due snapshot missing"):
            self.fill("normal",t,ref,"sell","10")
        out,h=self.fill("risk",t,ref,"sell","10",True)
        self.assertIn(["upbit","BTC","0"],out["state"]["balances"])
        self.assertFalse(verify_shadow(self.root,self.meta,h)["complete"])
    def test_risk_flag_cannot_open_or_exceed_inventory(self):
        t=T+timedelta(seconds=4);ref=self.raw(t)
        with self.assertRaisesRegex(Blocked,"emergency path only"):
            self.fill("bad",t,ref,"buy","1",True)
        with self.assertRaises(Blocked):
            self.fill("bad2",t,ref,"sell","1",True)
        self.assertEqual(self.r.replay()[0]["paper_event_count"],0)
    def test_auto_partial_uses_remaining_depth_then_next_update(self):
        self.buy();t=T+timedelta(seconds=8);ref=self.raw(t,qty=20)
        def reduce(id,t,ref,head):
            return self.r.reduce_available(id,execution=ref,signal=t-timedelta(seconds=2),observed=t,
                reason="risk fixture",expected_head=head)
        o,h=reduce("partial",t,ref,self.r.replay()[1])
        self.assertEqual(D(o["state"]["last_row"]["data"]["quantity"]),D(2))
        self.r=CapturedSpot(self.root,W)
        with self.assertRaisesRegex(Blocked,"no executable risk reduction depth"):
            reduce("reused",t,ref,h)
        later=t+timedelta(seconds=2)
        o,h=reduce("remainder",later,self.raw(later,qty=100),h)
        self.assertEqual(D(o["state"]["last_row"]["data"]["quantity"]),D(8))
        self.assertEqual(self.r.replay(h)[0]["paper_event_count"],3)
    def test_stale_and_pre_signal_still_rejected(self):
        self.buy();t=T+timedelta(seconds=14)
        stale=self.raw(t,requested=t-timedelta(seconds=9),received=t-timedelta(seconds=7))
        prior=self.r.replay()
        with self.assertRaises(Blocked):
            self.fill("stale",t,stale,"sell","2",True)
        self.assertEqual(self.r.replay(),prior)

if __name__=="__main__":unittest.main()
