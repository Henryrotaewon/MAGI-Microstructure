import unittest
from decimal import Decimal as D
from preflight import Blocked
from dot_gate_funding_audit import SyntheticIsolatedFunding,check_public
from pathlib import Path
import json

class FundingAudit(unittest.TestCase):
    def position(self,side=1):
        return SyntheticIsolatedFunding(10,D(".0001"),side,1,28800,28800,D("20"))
    def event(self,t=28800,mark_s=28800,rate=".001",kind="SYNTHETIC_EXACT_MARK"):
        return dict(kind=kind,settled_s=t,mark_s=mark_s,mark="50000",rate=rate)
    def test_long_and_short_equal_opposite(self):
        e=self.event()
        self.assertEqual(self.position().replay([e])["margin"],D("19.95"))
        self.assertEqual(self.position(-1).replay([e])["margin"],D("20.05"))
        self.assertEqual(self.position().replay([self.event(rate="-.001")])["margin"],D("20.05"))
    def test_replay_hash_and_funding_once(self):
        events=[self.event(),self.event(t=57600,mark_s=57600)]
        a=self.position().replay(events)
        self.assertEqual(a,self.position().replay(events))
        self.assertEqual(a["rows"][1]["body"]["previous"],a["rows"][0]["hash"])
        self.assertEqual(a["margin"],D("19.90"))
        with self.assertRaises(Blocked):self.position().replay([events[0],events[0]])
    def test_missing_or_adjacent_price_rejected(self):
        for e in [self.event(mark_s=28799),self.event(kind="ADJACENT_PUBLIC_MARK"),self.event(t=57600,mark_s=57600)]:
            with self.assertRaises(Blocked):self.position().replay([e])
    def test_exhaustion_not_clipped(self):
        with self.assertRaises(Blocked):self.position().replay([self.event(rate="1")])
    def test_real_rate_cannot_settle_without_exact_mark(self):
        f=Path("gate_public_20261230/funding.json")
        if not f.exists():self.skipTest("separately stored public evidence not restored")
        o=check_public(json.loads(f.read_text()))
        self.assertFalse(o["venue_admitted"]);self.assertIsNone(o["funding_payment"])
        self.assertIsNone(o["settlement_mark"]);self.assertIsNotNone(o["realized_rate"]["rate"])
if __name__=="__main__":unittest.main()
