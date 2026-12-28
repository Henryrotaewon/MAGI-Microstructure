from datetime import datetime,timedelta
import json
import unittest
from preflight import *

T=datetime(2027,1,4,9,tzinfo=KST)
F=Fee("upbit","spot",D(".001"),"SYNTH-v1","synthetic fixture")
def q(*,venue="upbit",seq="1",shift=0,product="spot",symbol="BTC/KRW",
      bid="99",ask="100",depth="100"):
    d=T+timedelta(seconds=shift)
    return Quote(venue,symbol,product,seq,d,d+timedelta(seconds=1),
                 ((D(bid),D(depth)),),((D(ask),D(depth)),))
def when(qt): return qt.receipt+timedelta(seconds=1)
def signal(qt): return qt.venue_at-timedelta(seconds=1)

class TestMainRound(unittest.TestCase):
    def setUp(self): self.b=PaperLedger()
    def trade(self,qt,side="buy",qty="1",fee=F,fx=None,reason="test"):
        return self.b.spot(qt,side,D(qty),fee,when(qt),signal(qt),fx,reason=reason)

    def test_seed_single_cash(self):
        self.assertEqual(self.b.balance("upbit","KRW"),SEED_KRW)
        self.assertEqual(len(self.b.balances),1)
        with self.assertRaises(Blocked): PaperLedger(D("10000000"))
        with self.assertRaises(Blocked): PaperLedger(fixture=False)

    def test_buy_exact_cost(self):
        self.assertEqual(self.trade(q()),(D(100),D(".15")))
        self.assertEqual(self.b.balance("upbit","KRW"),D("4999899.85"))
        self.assertEqual(self.b.balance("upbit","BTC"),1)

    def test_sell_includes_cost_and_loss(self):
        self.trade(q())
        self.trade(q(seq="2",shift=3),side="sell")
        self.assertEqual(self.b.balance("upbit","KRW"),SEED_KRW-D("1.2985"))
        self.assertEqual(self.b.balance("upbit","BTC"),0)

    def test_negative_stock_rejected_no_mutation(self):
        before=self.b.rows
        with self.assertRaisesRegex(Blocked,"inventory"): self.trade(q(),side="sell")
        self.assertEqual(self.b.rows,before)
        self.assertEqual(self.b.balance("upbit","BTC"),0)

    def test_cash_insufficient(self):
        with self.assertRaisesRegex(Blocked,"cash"): self.trade(q(ask="6000000",bid="5999999"))
        self.assertEqual(self.b.balance("upbit","KRW"),SEED_KRW)

    def test_depth_budget_reuse(self):
        book=q()
        self.trade(book,qty="6"); self.trade(book,qty="4")
        with self.assertRaisesRegex(Blocked,"depth"): self.trade(book)
        self.trade(q(seq="2",shift=3),qty="10")
        self.assertEqual(self.b.balance("upbit","BTC"),20)

    def test_failed_fill_does_not_consume_depth(self):
        book=q()
        with self.assertRaises(Blocked): self.trade(book,qty="11")
        self.trade(book,qty="10")
        self.assertEqual(self.b.balance("upbit","BTC"),10)

    def test_same_snapshot_rewriting_blocked(self):
        self.trade(q())
        with self.assertRaises(Blocked): self.trade(q(depth="200"))

    def test_historical_snapshot_blocked(self):
        self.trade(q(seq="2",shift=3))
        with self.assertRaises(Blocked): self.trade(q())

    def test_stale_and_presignal_quote(self):
        qt=q()
        with self.assertRaises(Blocked): self.b.spot(qt,"buy",D(1),F,T+timedelta(seconds=6),signal(qt))
        with self.assertRaises(Blocked): self.b.spot(qt,"buy",D(1),F,when(qt),qt.receipt)

    def test_mismatched_fee_and_product(self):
        with self.assertRaises(Blocked): self.trade(q(),fee=Fee("okx","spot",D(".001"),"v","test"))
        with self.assertRaises(Blocked): self.trade(q(product="linear"))
        with self.assertRaises(Blocked): F.validate("upbit","spot",False)

    def test_transfer_lock_and_only_count_once(self):
        self.trade(q(),qty="2")
        dep=T+timedelta(seconds=3); arrive=dep+timedelta(minutes=10)
        self.b.transfer("transfer1","upbit","bithumb","BTC",D(2),D(".01"),dep,arrive,
                        network="fixture",evidence="fixture data",enabled=True)
        self.assertEqual(self.b.inventory("BTC"),D("1.99"))
        self.assertEqual(self.b.balance("upbit","BTC"),0)
        self.assertEqual(self.b.balance("bithumb","BTC"),0)
        with self.assertRaises(Blocked): self.b.arrive("transfer1",dep,evidence="fixture")
        self.b.arrive("transfer1",arrive,evidence="confirmed fixture")
        self.assertEqual(self.b.inventory("BTC"),D("1.99"))
        self.assertEqual(self.b.balance("bithumb","BTC"),D("1.99"))

    def test_transfer_disabled(self):
        self.trade(q())
        with self.assertRaises(Blocked):
            self.b.transfer("x","upbit","bithumb","BTC",D(1),D(".01"),T+timedelta(seconds=3),
                            T+timedelta(minutes=10),network="fixture",evidence="fixture",enabled=False)

    def test_pair_skew(self):
        a,b=q(),q(venue="bithumb",shift=2)
        sync_pair(a,b,when(b),signal(a))
        b=q(venue="bithumb",shift=3)
        with self.assertRaises(Blocked): sync_pair(a,b,when(b),signal(a))

    def test_one_leg_only_then_real_next_quote(self):
        # Independent buy/sell legs: destination has no inventory; source must unwind.
        a,b=q(),q(venue="bithumb")
        sync_pair(a,b,when(a),signal(a))
        self.trade(a)
        fb=Fee("bithumb","spot",D(".001"),"fixture","fixture")
        with self.assertRaises(Blocked): self.trade(b,side="sell",fee=fb)
        unwind=q(seq="2",shift=3,bid="97")
        self.trade(unwind,side="sell",reason="one_leg_unwind")
        self.assertEqual(self.b.balance("upbit","KRW"),SEED_KRW-D("3.2955"))
        self.assertEqual(json.loads(self.b.rows[-1])["data"]["reason"],"one_leg_unwind")

    def test_append_only_evidence_hash(self):
        self.trade(q()); row=self.b.rows[0]
        self.trade(q(seq="2",shift=3),side="sell")
        self.assertEqual(self.b.rows[0],row)
        self.assertEqual(json.loads(self.b.rows[1])["previous_hash"],digest(row))
        self.assertIn("received_at",json.loads(row)["data"])
        self.assertIn("balances_after",json.loads(row))

    def test_fx_primary_and_fallback(self):
        self.assertEqual(FX("upbit",D(1400),T,T,"id").validate(T),1400)
        with self.assertRaises(Blocked): FX("bithumb",D(1400),T,T,"id").validate(T)
        self.assertEqual(FX("bithumb",D(1401),T,T,"id",True).validate(T),1401)
        with self.assertRaises(Blocked): FX("upbit",D(1400),T,T,"id").validate(T+timedelta(seconds=6))
        with self.assertRaises(Blocked): self.trade(q(symbol="BTC/USDT"))

    def test_linear_tier_and_source(self):
        terms=LinearTerms("binance","okx","BTC/USDT",D(".01"),D(1),D(1),D(100),D(20),D(".005"),T,"fixture")
        self.assertEqual(terms.quantity(D(".037"),D(8),T),D(".03"))
        with self.assertRaises(Blocked): terms.quantity(D(".03"),D(75),T)
        with self.assertRaises(Blocked): terms.quantity(D(".03"),D(8),T,arbitrage=True)
        with self.assertRaises(Blocked): terms.quantity(D(2),D(8),T)
        with self.assertRaises(Blocked): terms.quantity(D(".03"),D(8),T+timedelta(seconds=601))

    def test_realized_funding_sign(self):
        self.assertEqual(funding(1,D(2),D(100),D(".001")),D("-.2"))
        self.assertEqual(funding(-1,D(2),D(100),D(".001")),D(".2"))
        self.assertEqual(funding(-1,D(2),D(100),D("-.001")),D("-.2"))

    def test_liquidation_fixture(self):
        self.assertFalse(liquidation_trigger(1,D(1),D(100),D(98),D(10),D(".005"),D(".001")))
        self.assertTrue(liquidation_trigger(1,D(1),D(100),D(90),D(10),D(".005"),D(".001")))
        self.assertTrue(liquidation_trigger(-1,D(1),D(100),D(110),D(10),D(".005"),D(".001")))
        self.assertTrue(liquidation_trigger(1,D(1),D(100),D(91),D(10),D(".005"),D(".001"),D(-1)))
        with self.assertRaises(Blocked): liquidation_credit(D(0),confirmed=False,evidence="")
        with self.assertRaises(Blocked): liquidation_credit(D(-1),confirmed=True,evidence="fixture")
        self.assertEqual(liquidation_credit(D(0),confirmed=True,evidence="fixture"),0)

    def test_mdd_observation(self):
        day=datetime(2027,1,5,7,30,tzinfo=KST)
        self.assertEqual(mdd([(T,"start",SEED_KRW),(T+timedelta(seconds=3),"post_fill",D(6000000)),(day,"daily",D(4500000))]),25)
        with self.assertRaises(Blocked): mdd([(T,"start",SEED_KRW),(day+timedelta(minutes=1),"daily",D(4500000))])

    def test_audit_symmetric(self):
        t=T.replace(hour=20)
        self.assertEqual(audit_state("0","16",False,t),"provisional")
        self.assertEqual(audit_state("0","-16",False,t.replace(hour=21)),"overdue_provisional")
        self.assertEqual(audit_state("0","-16",True,t),"confirmed")
        self.assertEqual(audit_state("0","15",False,t),"normal")

    def test_rounds_points(self):
        self.assertEqual([x[0].day for x in ROUNDS],[4,12,20])
        self.assertEqual([round_points(3,x) for x in range(1,6)],[15,12,9,6,3])
        self.assertEqual(round_points(3,1,ledger_submitted=False),0)

    def test_missing_approval_blocks_all(self):
        self.assertFalse(readiness()["enabled"])
        self.assertEqual(len(readiness()["missing"]),6)
        self.assertFalse(readiness(common_fee_table=True,common_fx=True)["enabled"])

if __name__=="__main__": unittest.main()
