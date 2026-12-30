import unittest,json
from decimal import Decimal as D
from pathlib import Path
from preflight import Blocked
from dot_gate_scope_20261230 import normal_execution_cost,tiered_margin,isolated_one_way,real_terms_report

def t(i,lim,mmr,d,cap):
    return dict(tier=i,limit=lim,mmr=mmr,deduction=d,maxleverage=cap)
class GateScope(unittest.TestCase):
    def test_exact_normal_fee_scope(self):
        p=dict(venue="gate",symbol="BTC_USDT",product="linear_perpetual",settle="USDT",notional="1000")
        a=normal_execution_cost(**p);self.assertEqual(a["standard_taker"],D(".5"));self.assertEqual(a["host_extra"],D(".5"));self.assertEqual(a["total"],D(1))
        for field,val in [("symbol","ETH_USDT"),("product","spot"),("settle","BTC")]:
            bad=dict(p);bad[field]=val
            with self.assertRaises(Blocked):normal_execution_cost(**bad)
    def test_official_document_maintenance(self):
        tiers=[t(1,"1000000",".004","0","125"),t(2,"1500000",".0045","500","111"),t(3,"2000000",".005","1250","100")]
        a=tiered_margin("1800000",tiers)
        self.assertEqual(a["pure_maintenance"],D("7750"));self.assertEqual(a["liquidation_reserve"],D("1350"));self.assertEqual(a["total_maintenance"],D("9100"))
    def test_actual_risk_tiers_separate_from_historical_example(self):
        p=Path("gate_public_20261230/result.json")
        if not p.exists():self.skipTest("separately archived public risk evidence")
        r=real_terms_report(p);self.assertEqual(r["tier_arithmetic_cases"],40);self.assertFalse(r["official_product_admission"])
    def test_liquidation_calculated_not_fake_execution(self):
        terms=dict(enable_decimal=False,min_size="1",max_size="1000",multiplier=".0001",max_leverage="100")
        tiers=[t(1,"1000000",".003","0","100")]
        kw=dict(terms=terms,tiers=tiers,contracts=10,entry="50000",leverage="10",side=1,margin_after_funding="5.0375")
        a=isolated_one_way(mark="50000",**kw);self.assertFalse(a["liquidation_trigger"]);self.assertEqual(a["initial_margin_formula"],D("5.0375"))
        b=isolated_one_way(mark="45000",**kw);self.assertTrue(b["liquidation_trigger"]);self.assertIsNone(b["actual_settlement"])
        self.assertAlmostEqual(b["margin_equity"]+D(".001")*(b["bankruptcy_reference"]-D("45000")),b["bankruptcy_fee_reference"],places=20)
if __name__=="__main__":unittest.main()
