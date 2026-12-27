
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
                self.assertEqual(e.STATE,before); self.assertEqual(snap["version"],"1.3.0"); self.assertEqual(snap["state_schema"],"1.0.0")
                self.assertEqual(snap["start"],e.stamp(100)); self.assertTrue(snap["risk_brake"]["active"]); self.assertEqual(snap["trades"],2)
                self.assertEqual(snap["venues"]["upbit"]["trade_summary"]["net_realized_krw"],100)
            finally: e.FILE=old; e.STATE=oldstate

    def test_pause(self):
        losses=[dict(proceeds=90,cost=100,exit=i) for i in range(3)]
        self.assertEqual(e.pause_until({"trades":losses[:2]}),0)
        self.assertEqual(e.pause_until({"trades":losses}),3602)
        self.assertEqual(e.pause_until({"trades":losses+[dict(cost=1,proceeds=2)]}),0)

    def test_retest(self):
        btc=[[i*60000,100,100,100,100,1] for i in range(40)]
        r=copy.deepcopy(btc)
        r[-3][2:6]=[101,100,101,4]
        r[-2][1:]=[101,102,101,102,4]
        r[-1][1:]=[101.3,102,101.1,101.8,2]
        self.assertEqual(e.confirmed(r,btc)["bar"],r[-1][0])
        self.assertIsNone(e.confirmed(r,btc[:-1]))
        btc[-1][4]=99
        self.assertIsNone(e.confirmed(r,btc))
        btc[-1][4]=100
        for low in (99,101.7):
            r[-1][3]=low
            self.assertIsNone(e.confirmed(r,btc))
