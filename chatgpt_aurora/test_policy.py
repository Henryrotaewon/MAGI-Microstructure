import unittest,copy,tempfile,json
from pathlib import Path
from unittest.mock import patch
import engine as e

def trade(pnl): return {"cost":1000.,"proceeds":1000.+pnl,"reason":"trailing" if pnl>0 else "volatility_stop","entry":100.,"exit":101.}

class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.old,self.file=e.STATE,e.FILE
        self.tmp=tempfile.TemporaryDirectory();e.FILE=Path(self.tmp.name)/"state.json"
        e.initialize(1345.5,100.)
        e.STATE["mdd"]=.25
        self.s=e.STATE["sleeves"]["bithumb"]
    def tearDown(self):
        e.STATE,e.FILE=self.old,self.file;self.tmp.cleanup()
    def test_shadow_never_changes_scored_sleeves(self):
        before=copy.deepcopy(e.STATE["sleeves"])
        nav=e.snapshot(101)["nav_krw"]
        p=e.policy_init(self.s,101)
        p["shadow"]["cash"]+=5000
        p["shadow"]["trades"]=[trade(20)]
        self.assertEqual(e.STATE["sleeves"],before)
        self.assertEqual(e.snapshot(101)["nav_krw"],nav)
        self.assertEqual(e.snapshot(101)["trades"],0)
        e.save()
        self.assertEqual(json.loads(e.FILE.read_text())["sleeves"],before)
    def test_positive_forward_only(self):
        p=e.policy_init(self.s,100)
        p["shadow"]["trades"]=[trade(10),trade(-30),trade(10)]
        self.assertEqual(e.policy_tick(self.s,101)["mode"],"shadow")
        p["shadow"]["trades"]=[trade(10),trade(-5),trade(10)]
        self.assertEqual(e.policy_tick(self.s,102)["mode"],"pilot")
        self.assertEqual(p["pilot_start"],0)
    def test_preexisting_position_prevents_promotion(self):
        p=e.policy_init(self.s,100)
        p["shadow"]["trades"]=[trade(10),trade(-5),trade(10)]
        self.s["positions"]["X"]={"qty":1,"cost":1,"mark":1,"mark_at":100}
        self.assertEqual(e.policy_tick(self.s,101)["mode"],"shadow")
    def test_pilot_cap(self):
        p=e.policy_init(self.s,100);sh=p["shadow"]
        b={"bids":[[100,1000000]],"asks":[[100.01,1000000]],"_receipt":100}
        f={"close":100.,"level":99.,"bar":0,"stop":.03}
        nav=e.sleeve_nav(sh)
        self.assertTrue(e.buy(sh,"ETH/KRW",b,.0025,f,100,.5))
        self.assertLessEqual(sh["positions"]["ETH/KRW"]["cost"],nav*.125+1e-6)
        self.assertEqual(len(self.s["positions"]),0)
    def test_pilot_failure_archives_without_resetting_actual(self):
        p=e.policy_init(self.s,100)
        p["mode"]="pilot";p["pilot_start"]=0
        self.s["trades"]=[trade(-20),trade(-30)]
        before=copy.deepcopy(self.s)
        result=e.policy_tick(self.s,101)
        self.assertEqual(result["mode"],"shadow")
        self.assertEqual(self.s,before)
        self.assertEqual(len(result["epochs"]),1)
    def test_pilot_success(self):
        p=e.policy_init(self.s,100);p["mode"]="pilot"
        self.s["trades"]=[trade(20),trade(-5),trade(10)]
        self.assertEqual(e.policy_tick(self.s,101)["mode"],"active")
        self.assertEqual(p["pilot_start"],3)
    def test_cost_hurdle(self):
        mock={"close":100}
        btc=[[i,100,100,100,100,1] for i in range(40)]
        low=copy.deepcopy(btc);low[-1][4]=101
        high=copy.deepcopy(btc);high[-1][4]=102
        with patch("engine.confirmed",return_value=mock):
            self.assertIsNone(e.fee_confirmed(low,btc,.0025))
            self.assertEqual(e.fee_confirmed(high,btc,.0025),mock)
    def test_no_promotion_high_mdd(self):
        p=e.policy_init(self.s,100);p["mdd"]=.031
        p["shadow"]["trades"]=[trade(10),trade(-5),trade(10)]
        self.assertEqual(e.policy_tick(self.s,101)["mode"],"shadow")
if __name__=="__main__": unittest.main()
