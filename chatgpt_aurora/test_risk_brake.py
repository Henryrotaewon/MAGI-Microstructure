
import unittest, tempfile, copy
from pathlib import Path
import engine as e
class RiskBrakeTests(unittest.TestCase):
    def test_risk_brake(self):
        old=e.STATE
        try:
            e.STATE={"mdd":.07999}; self.assertEqual(e.risk_limits(),(.45,.0175))
            e.STATE={"mdd":.08}; self.assertEqual(e.risk_limits(),(.25,.01))
            s={"cash":10000.,"positions":{}}
            b={"bids":[[100,1000]],"asks":[[100.01,1000]],"_receipt":99}
            self.assertTrue(e.buy(s,"ETH",b,.001,{"close":100,"level":99,"bar":0,"stop":.025},100))
            self.assertLessEqual(s["positions"]["ETH"]["cost"],2500.00001)
        finally: e.STATE=old
    def test_snapshot_preserves_ledger_and_start(self):
        old,oldstate=e.FILE,e.STATE
        with tempfile.TemporaryDirectory() as d:
            try:
                e.FILE=Path(d)/"state.json"; e.initialize(1345.5,100)
                s=e.STATE["sleeves"]["upbit"]; s["trades"]=[{"cost":1000,"proceeds":900,"reason":"volatility_stop"},{"cost":1000,"proceeds":1200,"reason":"trailing"}]
                e.STATE["mdd"]=.11351; before=copy.deepcopy(e.STATE); snap=e.snapshot(101)
                self.assertEqual(e.STATE,before); self.assertEqual(snap["version"],"1.1.0"); self.assertEqual(snap["state_schema"],"1.0.0")
                self.assertEqual(snap["start"],e.stamp(100)); self.assertTrue(snap["risk_brake"]["active"]); self.assertEqual(snap["trades"],2)
                self.assertEqual(snap["venues"]["upbit"]["trade_summary"]["net_realized_krw"],100)
            finally: e.FILE=old; e.STATE=oldstate
