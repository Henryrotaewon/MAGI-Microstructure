from datetime import datetime,timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import copy,unittest
from preflight import D,KST,Blocked
from readiness_v2 import schedule
from host_product_policy_1539 import *
W=schedule()[0]
def at(day,h,m=0):return datetime(2027,1,day,h,m,tzinfo=KST)
def fee(p,rate=".001",checked=None):
    return dict(product=p.json(),rate=rate,basis="undiscounted_regular_market_taker",official=True,
                url="https://www.gate.com/announcements/article/50390",checked_at=(checked or datetime(2026,12,31,12,tzinfo=KST)).isoformat())
def record(p,reported=None,rate=".001"):
    r=reported or datetime(2026,12,31,17,tzinfo=KST)
    return dict(policy=POLICY,round=1,participant=SELF,product=p.json(),verified_at=(r-timedelta(minutes=1)).isoformat(),
                reported_at=r.isoformat(),fee=fee(p,rate),circular_report=CIRCULATION_URL,
                checks={x:"synthetic-proof:"+x for x in COMMON_CHECKS|DERIVATIVE_CHECKS},
                calculation_sha256="a"*64)
class ProductPolicy(unittest.TestCase):
    def test_table_floors_all_symbols(self):
        for venue in OVERSEAS:
            for symbol in ("BTC/USDT","ETH/USDT","XRP/USDT"):
                p=Product(venue,symbol,"spot","USDT")
                self.assertEqual(approved_cost(p,fee(p,".0000"),"1000",at(2,14))["total"],D("1.5"))
                p=Product(venue,symbol,"linear_perpetual","USDT")
                self.assertEqual(approved_cost(p,fee(p,".0004"),"1000",at(2,14))["total"],D("1"))
    def test_higher_official_rate(self):
        p=Product("okx","BTC/USDT","spot","USDT")
        got=approved_cost(p,fee(p,".0015"),"1000",at(2,14))
        self.assertEqual(got["standard_taker"],D("1.5"));self.assertEqual(got["host_extra"],D(".5"))
    def test_received_asset_fee_no_extra_base_credit(self):
        p=Product("okx","BTC/USDT","spot","USDT");f=fee(p)
        b=received_asset_deltas(p,f,"buy","0.01","500",at(2,14),fee_asset_source="https://www.okx.com/fees")
        self.assertEqual(b["base_delta"],D(".00999"));self.assertEqual(b["quote_delta"],D("-500.25"))
        self.assertEqual(b["standard_fee_asset"],"BTC");self.assertEqual(b["standard_fee_quote_equiv"],D(".5"))
        s=received_asset_deltas(p,f,"sell",".00999","499.5",at(2,14),fee_asset_source="https://www.okx.com/fees")
        self.assertEqual(s["base_delta"],D("-.00999"));self.assertEqual(s["quote_delta"],D("498.75075"))
        with self.assertRaises(Blocked):received_asset_deltas(Product("gate","BTC/USDT","spot","USDT"),f,"buy",".01","500",at(2,14),fee_asset_source="https://www.okx.com/fees")
    def test_existing_krw_cost_same(self):
        for v,expected in (("upbit","1"),("bithumb","3")):
            p=Product(v,"BTC/KRW","spot","KRW")
            self.assertEqual(approved_cost(p,fee(p,"0"),"1000",at(2,14))["total"],D(expected))
    def test_fee_evidence_inapplicable_or_promo(self):
        p=Product("gate","BTC_USDT","linear_perpetual","USDT")
        for changes in ({"official":False},{"basis":"liquidation_reserve"},{"product":Product("gate","ETH_USDT","linear_perpetual","USDT").json()},{"checked_at":at(3,9).isoformat()}):
            f=fee(p);f.update(changes)
            with self.assertRaises(Blocked):official_rate(p,f,at(2,14))
    def test_initial_and_middle_activation(self):
        p=Product("gate","BTC_USDT","spot","USDT")
        self.assertEqual(validate_admission(record(p),W)["activation"],W.starts)
        self.assertEqual(validate_admission(record(p,at(3,15,39)),W)["activation"],at(4,9))
        self.assertEqual(validate_admission(record(p,at(4,8,59)),W)["activation"],at(5,9))
        self.assertEqual(validate_admission(record(p,datetime(2026,12,31,18,1,tzinfo=KST)),W)["activation"],at(1,9))
    def test_other_product_no_deadline_crosscheck(self):
        p=Product("other-exchange","X/Y","option","USDT");r=record(p,at(5,14),".002")
        with self.assertRaises(Blocked):validate_admission(r,W)
        r["crosscheck"]=dict(participant="Claude",fee_url=r["fee"]["url"],rate=".002",checked_at=at(5,13).isoformat(),receipt=CIRCULATION_URL)
        self.assertEqual(validate_admission(r,W)["activation"],at(6,9))
        r["crosscheck"]["participant"]=SELF
        with self.assertRaises(Blocked):validate_admission(r,W)
    def test_fee_confirmation_not_product_admission(self):
        p=Product("gate","BTC_USDT","linear_perpetual","USDT");r=record(p)
        del r["checks"]["margin_liquidation_or_not_applicable_proof"]
        with self.assertRaises(Blocked):validate_admission(r,W)
        r=record(p);del r["checks"]["capital_route_or_prefund"]
        with self.assertRaises(Blocked):validate_admission(r,W)
    def test_append_only_registry_time_and_duplicate(self):
        p=Product("gate","BTC_USDT","spot","USDT")
        with TemporaryDirectory() as tmp:
            j=ProductAdmissionJournal(Path(tmp)/"aurora-product-admission-r1.jsonl",W)
            row=j.append(record(p,at(3,15,39)));h=row["hash"]
            with self.assertRaises(Blocked):j.eligible(p,at(4,8,59),expected_head=h)
            self.assertEqual(j.eligible(p,at(4,9),expected_head=h)["standard_rate"],"0.001")
            with self.assertRaises(Blocked):j.append(record(p,at(4,12)),expected_head=h)
            with self.assertRaises(Blocked):j.eligible(p,at(4,9),expected_head="b"*64)
    def test_third_party_fee_cross_not_activation(self):
        p=Product("other","BTC_USD","other","USD");r=record(p,at(10,8))
        r["crosscheck"]=dict(participant="Claude",fee_url=r["fee"]["url"],rate=r["fee"]["rate"],checked_at=at(9,13).isoformat(),receipt=CIRCULATION_URL)
        with self.assertRaises(Blocked):validate_admission(r,W)
    def route(self):
        p=dict(src="gate",dest="upbit",asset="USDT",network="TRC20",withdrawal_enabled=True,deposit_enabled=True,
               withdrawal_ref="https://www.gate.com/help/guide/faq/16394",deposit_ref="https://www.upbit.com/service_center/wallet_status",
               checked_at=at(3,8).isoformat(),minimum_withdrawal="5",minimum_deposit="3",
              official_withdrawal_fee=dict(venue="gate",asset="USDT",network="TRC20",official=True,
                  url="https://www.gate.com/help/guide/faq/16394",fixed="0.5",rate=".001",checked_at=at(3,8).isoformat()))
        return p
    def test_transfer_exact_coin_network_cost_lock(self):
        e=self.route();r=withdrawal_params(src="gate",dest="upbit",asset="USDT",network="TRC20",qty="100",at=at(3,9),evidence=e)
        self.assertEqual(r["fee"],D(".6"));self.assertEqual(r["net_qty"],D("99.4"))
        self.assertEqual(r["arrival"],at(3,9,15))
    def test_transfer_no_guess_wrong_network_disabled(self):
        for changes in (dict(official=False),dict(network="ERC20"),dict(asset="BTC"),dict(venue="okx")):
            e=self.route();e["official_withdrawal_fee"].update(changes)
            with self.assertRaises(Blocked):withdrawal_params(src="gate",dest="upbit",asset="USDT",network="TRC20",qty="100",at=at(3,9),evidence=e)
        e=self.route();del e["official_withdrawal_fee"]
        with self.assertRaises(Blocked):withdrawal_params(src="gate",dest="upbit",asset="USDT",network="TRC20",qty="100",at=at(3,9),evidence=e)
        e=self.route();e["withdrawal_enabled"]=False
        with self.assertRaises(Blocked):withdrawal_params(src="gate",dest="upbit",asset="USDT",network="TRC20",qty="100",at=at(3,9),evidence=e)
if __name__=="__main__":unittest.main()
