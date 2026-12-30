import unittest,json
from datetime import datetime,timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from preflight import D,Blocked
from dot_gate_capital_probe import acquire,gate_lock
from dot_public_capture import Archive,Capture,url_for
from durable_spot import timestamp,state
from test_dot_slot_scheduler import T
class GateCapitalTest(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.a=Archive(Path(tmp.name))
        self.signal=T;self.at=T+timedelta(seconds=2)
        self.ref=self.a.save(Capture("upbit","book","KRW-USDT",url_for("upbit","book","KRW-USDT"),T+timedelta(seconds=1),self.at,200,
            json.dumps([dict(market="KRW-USDT",timestamp=int((T+timedelta(seconds=1)).timestamp()*1000),level=0,
                orderbook_units=[dict(bid_price=1347,ask_price=1348,bid_size=2000,ask_size=2000)])]).encode()))
        self.depart=self.at+timedelta(seconds=1)
        self.e=dict(src="upbit",dest="gate",asset="USDT",network="Tron",withdrawal_enabled=True,deposit_enabled=True,
                    withdrawal_ref="synthetic",deposit_ref="synthetic",fee_ref="synthetic",
                    checked_at=self.depart.isoformat(),fee_asset="USDT",fee_qty="0")
    def test_actual_engine_purchase_and_no_synthetic_cash(self):
        b,r=acquire(self.a,self.ref,self.signal,self.at)
        self.assertEqual(r["gross_krw"],D(134800));self.assertEqual(r["cost_krw"],D("134.8"))
        self.assertEqual(b.balance("upbit","USDT"),100);self.assertEqual(b.balance("gate","USDT"),0)
        self.assertEqual(r["remaining_krw"],D("4865065.2"))
    def test_unknown_gate_minimum_fails_even_fixture(self):
        p,_=acquire(self.a,self.ref,self.signal,self.at);s=state(p)
        with self.assertRaisesRegex(Blocked,"minimum deposit"):gate_lock(p,self.depart,self.e,fixture=True)
        self.assertEqual(state(p),s)
        with self.assertRaisesRegex(Blocked,"no live"):gate_lock(p,self.depart,self.e,minimum_deposit="1")
        self.assertEqual(state(p),s)
    def test_synthetic_15m_lock_no_duplicate_and_early_arrival_blocked(self):
        p,_=acquire(self.a,self.ref,self.signal,self.at)
        gate_lock(p,self.depart,self.e,minimum_deposit="10",fixture=True)
        self.assertEqual(p.inventory("USDT"),100);self.assertEqual(p.balance("upbit","USDT"),0)
        self.assertEqual(p.balance("gate","USDT"),0);self.assertEqual(p.pending["capital-demo"]["amount"],100)
        with self.assertRaises(Blocked):p.arrive("capital-demo",self.depart+timedelta(seconds=899),evidence="synthetic")
        self.assertEqual(p.balance("gate","USDT"),0)
        p.arrive("capital-demo",self.depart+timedelta(seconds=900),evidence="synthetic scheduled completion")
        self.assertEqual(p.balance("gate","USDT"),100);self.assertEqual(p.inventory("USDT"),100)
        with self.assertRaises(Blocked):p.arrive("capital-demo",self.depart+timedelta(seconds=901),evidence="synthetic")
    def test_live_capture_replay_when_present(self):
        root=Path("gate_capital_buy_20261230_1159")
        if not root.exists():self.skipTest("separately stored quote")
        old=json.loads((root/"result.json").read_text());p,r=acquire(Archive(root/"raw"),old["source"],
              timestamp(old["signal"]),timestamp(old["observed"]))
        self.assertEqual(state(p),old["state"]);self.assertEqual(old["transfer_status"],"BLOCKED: Gate minimum deposit not verified")
if __name__=="__main__":unittest.main()
