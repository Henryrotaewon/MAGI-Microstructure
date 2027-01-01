import copy,unittest
from datetime import datetime,timedelta
from preflight import D,KST,Blocked
from readiness_v2 import common_fee,schedule,CIRCULATION_URL
from host_product_policy_1539 import Product,COMMON_CHECKS
from host_domestic_policy_1548 import *
T=datetime(2026,12,31,12,tzinfo=KST);W=schedule()[0]
def ev(p,r=None):
    return dict(product=p.json(),rate=DOMESTIC[p.venue] if r is None else r,official=True,basis="host_free_publicly_available_discount",
                no_volume_or_token_discount=True,execution_mode="paper_manual_equivalent",url=DOCS[p.venue],checked_at=T.isoformat())
class DomesticPolicy(unittest.TestCase):
    def test_all_four_actual_effective_rates(self):
        for v,rate,total in (("upbit",".0005","100"),("bithumb",".0004","90"),("coinone","0","50"),("digitalx","0","50")):
            p=Product(v,"BTC/KRW","spot","KRW")
            self.assertEqual(domestic_fee(p,ev(p),T).rate,D(rate))
            x=execution_cost(p,ev(p),"100000",T);self.assertEqual(x["total"],D(total));self.assertEqual(x["host_extra"],D("50"))
    def test_v3_historical_bithumb_fee_unchanged(self):
        self.assertEqual(common_fee("bithumb","spot","KRW").rate,D(".0025"))
        p=Product("bithumb","BTC/KRW","spot","KRW");self.assertEqual(fee_at(p,ev(p),T),D(".0004"))
    def test_no_api_or_token_discount(self):
        p=Product("coinone","BTC/KRW","spot","KRW")
        for patch in (dict(execution_mode="actual_open_api"),dict(no_volume_or_token_discount=False),dict(basis="VIP"),dict(rate=".0002")):
            a=ev(p);a.update(patch)
            with self.assertRaises(Blocked):domestic_fee(p,a,T)
    def test_overseas_floor_unchanged(self):
        p=Product("gate","BTC/USDT","spot","USDT")
        f=dict(product=p.json(),rate=".0015",basis="undiscounted_regular_market_taker",official=True,url="https://www.gate.com/fee",checked_at=T.isoformat())
        self.assertEqual(execution_cost(p,f,"1000",T)["total"],D("2"))
    def test_domestic_listed_but_verification_required(self):
        p=Product("digitalx","BTC/KRW","spot","KRW")
        r=dict(product=p.json(),policy=POLICY,participant="CHATGPT-AURORA",round=1,fee=ev(p),verified_at=T.isoformat(),
               reported_at=(T+timedelta(minutes=1)).isoformat(),checks={},circular_report=CIRCULATION_URL,calculation_sha256="a"*64)
        with self.assertRaises(Blocked):validate_admission(r,W)
        r["checks"]={k:"synthetic:"+k for k in COMMON_CHECKS}
        self.assertEqual(validate_admission(r,W)["activation"],W.starts)
        self.assertEqual(validate_admission(r,W)["standard_rate"],0)
    def test_late_activation_next_day(self):
        p=Product("coinone","BTC/KRW","spot","KRW");t=datetime(2027,1,4,15,39,tzinfo=KST)
        r=dict(product=p.json(),policy=POLICY,participant="CHATGPT-AURORA",round=1,fee=ev(p),verified_at=t.isoformat(),reported_at=t.isoformat(),
          checks={k:"synthetic:"+k for k in COMMON_CHECKS},circular_report=CIRCULATION_URL,calculation_sha256="a"*64)
        self.assertEqual(validate_admission(r,W)["activation"],datetime(2027,1,5,9,tzinfo=KST))
